import json, pathlib, subprocess
root = pathlib.Path(__file__).resolve().parents[1]
lock = json.loads((root / 'source-lock.json').read_text())
for name, spec in lock.items():
    path = root / spec['path']
    if not path.exists():
        subprocess.run(['git', 'clone', spec['url'], str(path)], check=True)
        subprocess.run(['git', '-C', str(path), 'checkout', '--detach', spec['commit']], check=True)
    head = subprocess.check_output(['git', '-C', str(path), 'rev-parse', 'HEAD'], text=True).strip()
    if head != spec['commit']:
        raise SystemExit(f'{name}: source revision differs from source-lock.json; refusing to overwrite checkout')
