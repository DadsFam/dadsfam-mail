"""Tiny conda-forge resolver (our own code) for the win-64 bundle."""
import fnmatch, json, re, sys
from functools import cmp_to_key

def vparts(v):
    v = v.lower().replace('_', '.').replace('-', '.')
    out = []
    for seg in v.split('.'):
        for tok in re.findall(r'\d+|[a-z]+', seg):
            out.append(int(tok) if tok.isdigit() else tok)
        out.append('|')
    return out

def vcmp(a, b):
    pa, pb = vparts(a), vparts(b)
    for x, y in zip(pa, pb):
        if x == y: continue
        if x == '|': return -1 if isinstance(y, int) or y == 'post' else 1
        if y == '|': return 1 if isinstance(x, int) or x == 'post' else -1
        if isinstance(x, int) and isinstance(y, int): return -1 if x < y else 1
        if isinstance(x, int): return 1   # numbers beat letters (1.0 > 1.0a)
        if isinstance(y, int): return -1
        return -1 if x < y else 1
    return (len(pa) > len(pb)) - (len(pa) < len(pb))

def one(ver, c):
    c = c.strip()
    if not c or c == '*': return True
    m = re.match(r'^(>=|<=|==|!=|~=|>|<|=)?(.*)$', c)
    op, val = m.group(1) or '', m.group(2)
    if op in ('', '=', '==') and '*' in val or (op == '' and val.endswith('*')):
        pre = val.rstrip('*').rstrip('.')
        return ver == pre or ver.startswith(pre + '.') or fnmatch.fnmatch(ver, val)
    if op == '=':
        return ver == val or ver.startswith(val + '.')
    if op in ('', '=='): return vcmp(ver, val) == 0
    if op == '!=': return vcmp(ver, val) != 0
    r = vcmp(ver, val.rstrip('.*') if op != '' else val)
    return {'>=': r >= 0, '<=': r <= 0, '>': r > 0, '<': r < 0, '~=': r >= 0}[op]

def vmatch(ver, spec):
    if spec is None: return True
    return any(all(one(ver, p) for p in alt.split(',')) for alt in spec.split('|'))

def parse(dep):
    parts = dep.split()
    name = parts[0]
    ver = parts[1] if len(parts) > 1 else None
    build = parts[2] if len(parts) > 2 else None
    return name, ver, build

def ok(pkg, ver, build):
    if not vmatch(pkg['version'], ver): return False
    if build and not fnmatch.fnmatch(pkg['build'], build): return False
    return True

def load(paths):
    idx = {}
    for p, sub in paths:
        d = json.load(open(p))
        for key in ('packages', 'packages.conda'):
            for fn, m in d.get(key, {}).items():
                m = dict(m, fn=fn, subdir=sub)
                idx.setdefault(m['name'], []).append(m)
    for n in idx:
        idx[n].sort(key=cmp_to_key(lambda a, b: vcmp(a['version'], b['version']) or (a.get('build_number', 0) - b.get('build_number', 0)) or ((a['fn'].endswith('.conda')) - (b['fn'].endswith('.conda')))), reverse=True)
    return idx

def solve(idx, roots, max_rounds=400):
    learned = {}
    for r in roots:
        n, v, b = parse(r)
        learned.setdefault(n, []).append((v, b))
    for rnd in range(max_rounds):
        cons = {k: list(v) for k, v in learned.items()}
        chosen = {}
        queue = [parse(r)[0] for r in roots]
        conflict = None
        while queue and not conflict:
            name = queue.pop(0)
            if name.startswith('__') or name in chosen:
                continue
            cands = [c for c in idx.get(name, []) if all(ok(c, v, b) for v, b in cons.get(name, []))]
            cands.sort(key=lambda c: any('<0.0a0' in x for x in c.get('constrains', [])))
            pick = None
            for cand in cands:
                good = True
                for d in cand.get('depends', []) + cand.get('constrains', []):
                    dn, dv, db = parse(d)
                    if dn in chosen and not ok(chosen[dn], dv, db):
                        good = False; break
                if good:
                    pick = cand; break
            if pick is None:
                if not cands:
                    sys.exit(f'no candidate for {name} with {cons.get(name)}')
                # the best candidate conflicts with an earlier pick: learn its needs and restart
                cand = cands[0]
                for d in cand.get('depends', []) + cand.get('constrains', []):
                    dn, dv, db = parse(d)
                    if dn in chosen and not ok(chosen[dn], dv, db):
                        conflict = (dn, dv, db, name)
                        break
                break
            chosen[name] = pick
            for d in pick.get('depends', []):
                dn, dv, db = parse(d)
                if dn.startswith('__'): continue
                cons.setdefault(dn, []).append((dv, db))
                queue.append(dn)
            for c in pick.get('constrains', []):
                cn, cv, cb = parse(c)
                cons.setdefault(cn, []).append((cv, cb))
        if not conflict:
            # re-verify
            for n, m in chosen.items():
                for d in m.get('depends', []):
                    dn, dv, db = parse(d)
                    if dn in chosen and not ok(chosen[dn], dv, db):
                        conflict = (dn, dv, db, n); break
                if conflict: break
        if not conflict:
            return chosen
        dn, dv, db, by = conflict
        print('round', rnd, 'learn', dn, dv, db, 'for', by, file=sys.stderr)
        learned.setdefault(dn, []).append((dv, db))
    sys.exit('gave up')

if __name__ == '__main__':
    idx = load([(sys.argv[1], 'win-64'), (sys.argv[2], 'noarch')])
    res = solve(idx, sys.argv[3:])
    for n, m in sorted(res.items()):
        print(m['subdir'], m['fn'], m.get('size', 0))
