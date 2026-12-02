"""Native account-flow tests: no real browser, app, auth, account data or host changes."""
import importlib.util,json,os,tempfile,unittest
from pathlib import Path
root=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('links',root/'overlay/usr/local/share/spawn-kiosk/browser/spawn_links.py');L=importlib.util.module_from_spec(spec);spec.loader.exec_module(L)
class NoCalls:
 def __getattr__(self,name):raise AssertionError('unmocked system operation: '+name)
L.subprocess=NoCalls()
class Fake:
 real=False
 def __init__(self,folder):self.folder=folder;self.calls=[];self.browser=False;self.fail=False
 def runtime_dir(self):return self.folder
 def now(self):return 1000
 def browser_running(self,profile):return self.browser
 def exe_of(self,pid):return '/opt/spawn/spawn-desktop-bin'
 def spawn_main_running(self):return False
 def forward(self,args,timeout):self.calls.append(args);return True
 def run(self,args,timeout):
  self.calls.append(args)
  if args[:3]==[L.SYSTEMCTL,'--user','show']:return 0,'42\n'
  return (1,'') if self.fail else (0,'')
 def launch(self,args):self.calls.append(args);self.browser=True
class Account(unittest.TestCase):
 def setUp(self):self.tmp=tempfile.TemporaryDirectory();self.f=Fake(self.tmp.name);L.SYSTEM=self.f;self.env={'HOME':self.tmp.name}
 def tearDown(self):self.tmp.cleanup()
 def test_new_binary_gets_warm_handoff(self):
  self.assertTrue(L.app_running());self.assertEqual(L.deliver('spawn://?auth=sign-in'),'warm')
  self.assertFalse(any('start' in a for a in self.f.calls))
 def test_login_is_spawn_not_google_account_settings(self):
  x=L.account('sign-in',self.env)
  self.assertEqual(x['phase'],'choose-provider')
  self.assertTrue(any('spawn://?auth=sign-in' in a for a in self.f.calls))
  data=(Path(self.tmp.name)/'account.json').read_text()
  self.assertNotIn('spawn://',data);self.assertNotIn('token',data)
 def test_cancel_and_explicit_browser_forget_distinct(self):
  self.assertEqual(L.account('cancel',self.env)['phase'],'cancelled')
  self.assertIn([L.SPAWN_BROWSER,'--close'],self.f.calls)
  self.assertEqual(L.account('forget',self.env)['phase'],'forgotten')
  self.assertIn([L.SPAWN_BROWSER,'--forget'],self.f.calls)
 def test_logout_forgets_browser_and_delegates_native_logout(self):
  L.account('sign-out',self.env)
  self.assertIn([L.SPAWN_BROWSER,'--forget'],self.f.calls)
  self.assertTrue(any('spawn://signout' in a for a in self.f.calls))
 def test_browser_return_does_not_claim_authenticated(self):
  L.open_link('spawn://auth/connected#handoff=example&code=example')
  x=L.account_status(self.env)
  self.assertEqual(x['phase'],'returned');self.assertNotIn('signed_in',x)
  self.assertNotIn('example',(Path(self.tmp.name)/'account.json').read_text())
 def test_desktop_auth_never_bounces_back_even_without_launch_environment(self):
  for url in ['https://www.spawn.co/desktop-connect?handoff=sample','https://www.spawn.co/auth/callback?code=sample','https://www.spawn.co/desktop-connect/return#code=sample']:
   self.assertEqual(L.route(url,{}),('web',url))
 def test_help_uses_official_connection_check(self):
  self.assertTrue(L.account('help',self.env)['browser_open'])
  self.assertIn([L.SPAWN_BROWSER,'https://www.spawn.co/desktop-links'],self.f.calls)
if __name__=='__main__':unittest.main()
