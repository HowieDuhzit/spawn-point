"""Pure policy tests: no host services, profiles, network calls or OpenCode runs."""
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

root = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader('spawn_hardware', str(root / 'overlay/usr/local/lib/spawn-kiosk/spawn-hardware'))
spec = importlib.util.spec_from_loader(loader.name, loader)
m = importlib.util.module_from_spec(spec)
loader.exec_module(m)


class HardwarePolicy(unittest.TestCase):
    def setUp(self):
        self.report = {'power_profiles': ['balanced', 'performance'], 'virtualization': 'none',
                       'on_ac': True, 'cpu_max_c': 45, 'current_profile': 'balanced'}

    def proposal(self, profile='performance'):
        return json.dumps({'power_profile': profile, 'reason': 'Check frame times and temperatures under load.'})

    def test_supported_and_eligible(self):
        self.assertEqual(m.validate_plan(self.proposal(), self.report)['power_profile'], 'performance')
        self.assertEqual(m.validate_plan(self.proposal('keep'), self.report)['power_profile'], 'keep')

    def test_reject_vm_hot_battery_unknown_temperature(self):
        for field, value in [('virtualization', 'kvm'), ('on_ac', False), ('cpu_max_c', None), ('cpu_max_c', 71)]:
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                m.validate_plan(self.proposal(), dict(self.report, **{field: value}))

    def test_reject_unsupported_profile_commands_and_extra_keys(self):
        for raw in [self.proposal('overclock'), self.proposal('balanced; reboot'),
                    '{"power_profile":"keep","reason":"ok","command":"reboot"}',
                    'sudo powerprofilesctl set performance', '[]']:
            with self.subTest(raw=raw), self.assertRaises((ValueError, TypeError)):
                m.validate_plan(raw, self.report)
        with self.assertRaises(ValueError):
            m.validate_plan(self.proposal(), dict(self.report, power_profiles=['balanced']))

    def test_apply_reprobes_and_keeps_profile_on_invalid_proposal(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder); (base / 'ai').mkdir()
            (base / 'hardware.json').write_text(json.dumps(self.report))
            (base / 'ai/result.json').write_text(json.dumps({'status': 'proposed', 'proposal': json.loads(self.proposal())}))
            with patch.object(m, 'BASE', base), patch.object(m.os, 'geteuid', return_value=0), \
                 patch.object(m, 'inventory', return_value=dict(self.report, cpu_max_c=90)), patch.object(m, 'command') as call:
                m.apply()
            call.assert_not_called()
            self.assertEqual(json.loads((base / 'status.json').read_text())['status'], 'needs-owner-review')
            self.assertTrue((base / 'complete').exists())

    def test_failed_change_attempts_rollback(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder); (base / 'ai').mkdir()
            (base / 'hardware.json').write_text(json.dumps(self.report))
            (base / 'ai/result.json').write_text(json.dumps({'status': 'proposed', 'proposal': json.loads(self.proposal())}))
            with patch.object(m, 'BASE', base), patch.object(m.os, 'geteuid', return_value=0), \
                 patch.object(m, 'inventory', return_value=self.report), patch.object(m, 'command', return_value=(1, '', '')) as call:
                m.apply()
            self.assertEqual(call.call_args_list[-1].args[0], ['/usr/bin/powerprofilesctl', 'set', 'balanced'])

    def test_default_model_limit_is_recorded_without_applying(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder); (base / 'ai').mkdir()
            (base / 'hardware.json').write_text(json.dumps(self.report))
            prompt = base / 'prompt.txt'; prompt.write_text('Return a power profile')
            actual_read = Path.read_text
            def fake_read(path, *args, **kwargs):
                if str(path).endswith('/hardware/prompt.txt'):
                    return 'Return a power profile'
                return actual_read(path, *args, **kwargs)
            with patch.object(m, 'BASE', base), patch.object(m.os, 'geteuid', return_value=987), \
                 patch.object(Path, 'read_text', fake_read), \
                 patch.object(m, 'command', side_effect=[(0, 'opencode v2.4.3', ''),
                                                        (1, '', 'Free usage limit reached')]) as call:
                m.review()
            result = json.loads((base / 'ai/result.json').read_text())
            self.assertEqual(result['status'], 'default-model-limit')
            self.assertNotIn('--model', call.call_args.args[0])
            self.assertNotIn('proposal', result)

    def test_default_model_and_privilege_boundary(self):
        code = Path(loader.path).read_text()
        self.assertNotIn("'--model'", code)
        service = (root / 'overlay/etc/systemd/system/spawn-hardware-review.service').read_text()
        self.assertIn('User=spawn-tuner', service)
        self.assertIn('ProtectSystem=strict', service)
        config = json.loads((root / 'overlay/usr/local/share/spawn-kiosk/hardware/opencode.json').read_text())
        self.assertNotIn('model', config)
        self.assertEqual(config['permissions'][0]['effect'], 'deny')


if __name__ == '__main__':
    unittest.main()
