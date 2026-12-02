"""Pure diagnostic policy tests; no host audio, services, GPU probes or network."""
import struct,array,importlib.machinery,importlib.util,json,math,os,tempfile,unittest,wave
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
def load(name):
    l=importlib.machinery.SourceFileLoader(name.replace('-','_'),str(ROOT/'overlay/usr/local/lib/spawn-kiosk'/name));s=importlib.util.spec_from_loader(l.name,l);m=importlib.util.module_from_spec(s);l.exec_module(m);return m
h=load('spawn-health');mic=load('spawn-microphone')
class Health(unittest.TestCase):
    def test_fallback_and_vm_never_pass_physical(self):
        probe={'device_ok':True,'info':{'vendor':'nvidia'}}
        self.assertTrue(h.gpu_state({'adapter':'hardware'},probe,'none')['physical_gpu_confirmed'])
        self.assertFalse(h.gpu_state({'adapter':'hardware'},probe,'kvm')['physical_gpu_confirmed'])
        self.assertTrue(h.gpu_state({'adapter':'hardware'},dict(probe,info={'description':'SwiftShader'}),'none')['software_fallback'])
        self.assertFalse(h.gpu_state({},probe,'none')['physical_gpu_confirmed'])
    def test_frame_tracks_not_mixed(self):
        e=[{'name':'DrawFrame','ph':'I','pid':1,'tid':2,'ts':i*16000} for i in range(10)]
        e += [dict(e[0],pid=4,ts=9000),dict(e[0])]
        self.assertEqual(h.frame_stats(e)['p95_ms'],16)
        self.assertEqual(h.frame_stats(e)['samples'],9)
        self.assertEqual(h.frame_stats([])['samples'],0)
    def test_capture_has_independent_deadline(self):
        code=(ROOT/'overlay/usr/local/lib/spawn-kiosk/spawn-microphone').read_text()
        self.assertIn("'/usr/bin/timeout','--signal=INT','--kill-after=2','4'",code)

    def test_audio_silence_and_tone(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'sample.wav'
            for amp,want in [(0,False),(5000,True)]:
                with wave.open(str(p),'wb') as f:
                    f.setparams((1,2,16000,0,'NONE','not compressed'))
                    f.writeframes(array.array('h',[int(amp*math.sin(i*.3)) for i in range(16000)]).tobytes())
                self.assertEqual(mic.levels(p)['signal_detected'],want)
    def test_trace_streaming_and_truncation(self):
        value={'traceEvents':[{'name':'noise','ts':1},{'name':'DrawFrame','ph':'I','pid':1,'tid':1,'ts':1000}], 'metadata':{}}
        text=json.dumps(value)
        self.assertEqual(len(h.filtered_trace(text[i:i+7] for i in range(0,len(text),7))),1)
        with self.assertRaises(ValueError):h.filtered_trace([text[:20]])

    def test_new_release_wrapper_and_window_class(self):
        update=load('spawn-update')
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder);(p/'resources').mkdir()
            data=json.dumps({'name':'@spawn/desktop','version':'0.7.122'}).encode()
            header=json.dumps({'files':{'package.json':{'size':len(data),'offset':'0'}}}).encode()
            padded=header+b'\0'*(-len(header)%4)
            (p/'resources/app.asar').write_bytes(struct.pack('<4I',4,len(padded)+8,len(padded)+4,len(header))+padded+data)
            (p/'spawn-desktop').write_text('#!/bin/bash\nexec ./spawn-desktop-bin "$@"\n')
            (p/'spawn-desktop-bin').write_bytes(b'\x7fELFfake')
            (p/'chrome-sandbox').write_bytes(b'helper')
            (p/'spawn-desktop.desktop').write_text('[Desktop Entry]\nStartupWMClass=spawn-desktop\n')
            update.check_tree(folder,'0.7.122')
            (p/'spawn-desktop-bin').unlink()
            with self.assertRaises(RuntimeError):update.check_tree(folder,'0.7.122')

    def test_temporary_debugging_and_privacy_contract(self):
        code=(ROOT/'overlay/usr/local/lib/spawn-kiosk/spawn-health').read_text()
        self.assertIn("finally:\n            MARKER.unlink",code)
        self.assertIn("--remote-debugging-port=0",code)
        self.assertIn('suppress_origin=True',code)
        self.assertNotIn('--no-sandbox',code)
        self.assertNotIn('--remote-allow-origins',code)
        self.assertNotIn('rmtree(PROFILE',code)
        shell=(ROOT/'overlay/usr/local/share/spawn-kiosk/shell.qml').read_text()
        self.assertIn('mic-record',shell);self.assertIn('mic-play',shell)
        self.assertNotIn('setVolume(source',shell[shell.index('case "mic-record"'):shell.index('case "account-signin"')])
if __name__=='__main__':unittest.main()
