import hashlib, json, os, subprocess, sys, tarfile, zipfile, io, urllib.request
repo = {}
for p, sub in (('current_repodata.json','win-64'),('noarch_current.json','noarch')):
    d = json.load(open(p))
    for k in ('packages','packages.conda'):
        for fn, m in d.get(k, {}).items(): repo[(sub, fn)] = m
dl = sys.argv[1]; prefix = sys.argv[2]
os.makedirs(dl, exist_ok=True); os.makedirs(prefix, exist_ok=True)
for line in open('solved.txt'):
    sub, fn, _ = line.split()
    m = repo[(sub, fn)]
    path = os.path.join(dl, fn)
    if not os.path.exists(path):
        subprocess.run(['curl','-sS','--fail','-o',path,f'https://conda.anaconda.org/conda-forge/{sub}/{fn}'], check=True)
    h = hashlib.sha256(open(path,'rb').read()).hexdigest()
    if h != m['sha256']: sys.exit(f'sha256 mismatch {fn}')
    if fn.endswith('.conda'):
        z = zipfile.ZipFile(path)
        inner = [n for n in z.namelist() if n.startswith('pkg-') and n.endswith('.tar.zst')][0]
        data = subprocess.run(['zstd','-dc'], input=z.read(inner), capture_output=True, check=True).stdout
        tf = tarfile.open(fileobj=io.BytesIO(data))
    else:
        tf = tarfile.open(path, 'r:bz2')
    tf.extractall(prefix, filter='data')
    print('ok', fn)
