import sys, os, json, zipfile, tarfile, io, subprocess
pk = sys.argv[1]
for fn in sorted(os.listdir(pk)):
    path = os.path.join(pk, fn)
    paths = None
    if fn.endswith(".conda"):
        with zipfile.ZipFile(path) as z:
            info = [n for n in z.namelist() if n.startswith("info-")][0]
            raw = subprocess.run(["zstd", "-dc"], input=z.read(info), capture_output=True).stdout
            with tarfile.open(fileobj=io.BytesIO(raw)) as t:
                paths = json.load(t.extractfile("info/paths.json"))
    elif fn.endswith(".tar.bz2"):
        with tarfile.open(path) as t:
            try:
                paths = json.load(t.extractfile("info/paths.json"))
            except KeyError:
                continue
    for p in (paths or {}).get("paths", []):
        if "prefix_placeholder" in p:
            print(fn.split("-")[0], p.get("file_mode"), p["_path"], p["prefix_placeholder"][:40])
