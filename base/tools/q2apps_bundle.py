#!/usr/bin/env python3
"""desk-455: the Quest-style menu (tools/q2apps) and our newer small programs as one file for the boot image; src/init/init unpacks it to
/usr/lib/q2apps.  The packers in Python take adds(); for the others:  python3 tools/q2apps_bundle.py OUT.tar.gz"""
import gzip, io, sys, tarfile
from pathlib import Path
R = Path(__file__).resolve().parent.parent; A = R / 'tools/q2apps'; P = R / 'image/prebuilt'
FILES = [A / n for n in ('panel.py', 'questui.py', 'camera.py', 'capture_bindings.py', 'room_setup.py', 'pose_wait.py', 'q2-vr-pose-wait.conf', 'settings.py', 'apk.py', 'scanout.py', 'lepton-patch.sh', 'q2-panel.service', 'q2-touch-tools.service',
                         'q2-scanout.service', 'q2-settings.path', 'q2-settings.service', 'q2-apk.path', 'q2-apk.service')] + [
    P / 'libq2tex.so', P / 'libXrApiLayer_Q2_quest.so', R / 'image/src/questapk/XrApiLayer_Q2_quest.json',
    P / 'island/q2haptics', R / 'image/src/island/q2haptics-run.sh', R / 'image/src/prof/q2update.py']

def bundle():
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode='w', format=tarfile.USTAR_FORMAT) as t:
        d = tarfile.TarInfo('q2apps'); d.type = tarfile.DIRTYPE; d.mode = 0o755; t.addfile(d)
        for f in FILES:
            b = f.read_bytes(); i = tarfile.TarInfo('q2apps/' + f.name); i.size = len(b); i.mode = 0o644 if f.suffix in ('.service', '.path', '.json', '.conf') else 0o755
            assert f.suffix not in ('.py', '.sh', '.service', '.path', '.conf') or b'\r' not in b, f'{f}: Windows line ends'
            t.addfile(i, io.BytesIO(b))
    return gzip.compress(raw.getvalue(), 9, mtime=0)   # no times or names: the same files give the same bytes

def adds():
    return {'usr/share/q2vr/q2apps.tar.gz': (bundle(), 0o100644), 'usr/bin/q2logo': ((P / 'q2logo').read_bytes(), 0o100755),
            'usr/share/q2logo.gz': ((P / 'q2logo.gz').read_bytes(), 0o100644)}

if __name__ == '__main__': Path(sys.argv[1]).write_bytes(bundle())
