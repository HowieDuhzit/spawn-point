import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
root = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('payload', root / 'scripts/spawn_payload.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
with tempfile.TemporaryDirectory(dir=root / 'tests') as temp:
    source, target = Path(temp) / 'source', Path(temp) / 'target'
    for d in ('etc', 'usr/local/share/spawn-kiosk', 'opt/spawn'):
        (source / d).mkdir(parents=True)
    target.mkdir()
    native = source / 'opt/spawn/native'
    expected_bytes = b'ELF-test\0\xff' * 100000
    native.write_bytes(expected_bytes)
    (source / 'payload-sha256.json').write_text(json.dumps({'opt/spawn/native': hashlib.sha256(expected_bytes).hexdigest()}))
    module.install_payload(source, target)
    assert (target / 'opt/spawn/native').read_bytes() == expected_bytes
    native.write_bytes(b'\0' * len(expected_bytes))
    try:
        module.install_payload(source, target)
    except RuntimeError as error:
        assert 'Embedded Spawn payload failed checksum' in str(error)
    else:
        raise AssertionError('a zero-filled source must be rejected')
    assert (target / 'opt/spawn/native').read_bytes() == expected_bytes, 'rejected source modified good target'
print('PASS: byte-complete payload copy; corrupt source rejected before changing the target')
