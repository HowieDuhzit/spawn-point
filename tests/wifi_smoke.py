"""Wi-Fi handoff without radios: parse synthetic iwd D-Bus JSON with the real
installer step, then write NetworkManager profiles and, when nmcli is present,
have NetworkManager's own offline parser read them back.
"""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

root = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / 'scripts'))
from spawn_payload import install_wifi

objects = {'type': 'a{oa{sa{sv}}}', 'data': [{
    '/net/connman/iwd/0/4': {'net.connman.iwd.Device': {'Name': {'type': 's', 'data': 'wlan0'}},
                             'net.connman.iwd.Station': {'State': {'type': 's', 'data': 'disconnected'}}},
    '/n/a': {'net.connman.iwd.Network': {'Name': {'type': 's', 'data': 'My Home  WiFi'}, 'Type': {'type': 's', 'data': 'psk'}, 'Connected': {'type': 'b', 'data': False}}},
    '/n/b': {'net.connman.iwd.Network': {'Name': {'type': 's', 'data': 'Cafe'}, 'Type': {'type': 's', 'data': 'open'}, 'Connected': {'type': 'b', 'data': True}}},
    '/n/c': {'net.connman.iwd.Network': {'Name': {'type': 's', 'data': 'Corp'}, 'Type': {'type': 's', 'data': '8021x'}, 'Connected': {'type': 'b', 'data': False}}},
}]}
ordered = {'type': 'a(on)', 'data': [[['/n/a', -4500], ['/n/c', -5000], ['/n/b', -7200]]]}
step = root / 'iso-overlay/usr/share/spawn-point/wifi.sh'
script = f'''source {step}
spawn_iwd_objects() {{ printf '%s\\n' '{json.dumps(objects)}'; }}
printf '%s\\n%s\\n' '{json.dumps(ordered)}' '{json.dumps(objects)}' | spawn_wifi_rows_from_json
echo "--"; spawn_wifi_stations
'''
rows, stations = subprocess.check_output(['bash', '-c', script], text=True).split('--\n')
assert rows.splitlines() == ['████  My Home  WiFi\t/n/a', '██░░  Cafe  (open)  [connected]\t/n/b'], rows
assert stations.strip() == '/net/connman/iwd/0/4\twlan0', stations

work = pathlib.Path(tempfile.mkdtemp())
try:
    cases = [({'ssid': 'My Home  WiFi', 'passphrase': ' p\\a;ss', 'security': 'psk', 'hidden': False}, 'My Home  WiFi', ' p\\a;ss'),
             ({'ssid': 'Café;1', 'passphrase': '', 'security': 'open', 'hidden': True}, 'Café;1', None),
             ({'ssid': '12345', 'passphrase': 'abcdefgh', 'security': 'psk', 'hidden': False}, '12345', 'abcdefgh')]
    for record, ssid, psk in cases:
        (work / 'r.json').write_text(json.dumps(record))
        path = install_wifi(work / 'r.json', work)
        assert os.stat(path).st_mode & 0o777 == 0o600
        if shutil.which('nmcli'):
            parsed = subprocess.run(['nmcli', '--offline', 'connection', 'modify', 'connection.autoconnect', 'yes'],
                                    stdin=path.open(), capture_output=True, text=True, check=True).stdout
            assert ('hidden=true' in parsed) == record['hidden']
            if psk is not None:
                assert 'key-mgmt=wpa-psk' in parsed
            raw = path.read_text()
            assert ('psk=' in raw) == (psk is not None)
    print('PASS: Wi-Fi scan parsing, enterprise filtered, root-only NM profiles' +
          (', NetworkManager parses them' if shutil.which('nmcli') else ' (nmcli absent: parse check skipped)'))
finally:
    shutil.rmtree(work)
