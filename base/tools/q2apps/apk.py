#!/usr/bin/python3
"""Starts a local Quest APK in VR through Valve's Lepton (q2-apk.path / the Files page of panel.py, or as root:
apk.py GAME.apk).  Needs Lepton, which Steam installs with "Lepton Development".

Lepton gets the same environment as from Steam, with a private app ID, so the install is kept for the next start.  The APK
runs with the real headset name, SteamVR's OpenXR loader and the layer in image/src/questapk."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess as sp
import sys
import zipfile
import zlib

HOME = Path('/home/steamos')
STEAM = HOME / '.local/share/Steam'
LEPTON = STEAM / 'steamapps/common/Lepton/lepton'
REQUEST = Path('/run/user/1000/q2-apk')
ERROR = Path('/run/q2-apk-error')   # shown by the panel
HERE = Path(__file__).resolve().parent
LAYER = Path('/usr/share/q2quest')
UNIT = 'q2-apk-game'
EYE_SCALE = 0.85
PACK_EYES_LOADER = 'fb0a743ce293707a6d1a94e5fef2bc87b60ee8aa'
AS_USER = ['runuser', '-u', 'steamos', '--']
# Lepton moves itself to its own process group, which a service's main process may not do; TERM lets it close Android
WRAPPER = 'trap "kill -TERM \\$c; wait \\$c" TERM; "$0" "$@" & c=$!; wait $c'


def build_id(data):
    """GNU build ID of an ELF file as hex, '' without one."""
    if data[:6] != b'\x7fELF\x02\x01':
        return ''
    phoff, = struct.unpack_from('<Q', data, 32)
    size, count = struct.unpack_from('<HH', data, 54)
    for i in range(count):
        kind, _, offset, _, _, length = struct.unpack_from('<IIQQQQ', data, phoff + i * size)
        end = min(offset + length, len(data))
        while kind == 4 and offset + 12 <= end:
            name, desc, note = struct.unpack_from('<III', data, offset)
            start = offset + 12 + (name + 3 & ~3)
            if note == 3 and data[offset + 12:offset + 16] == b'GNU\0':
                return data[start:start + desc].hex()
            offset = start + (desc + 3 & ~3)
    return ''


def inspect_apk(path):
    """(needs the Quest names, build ID of its OpenXR loader)"""
    with zipfile.ZipFile(path) as apk:
        names = set(apk.namelist())
        if 'AndroidManifest.xml' not in names:
            raise ValueError('This is not an Android app')
        if any(n.startswith('lib/') and n.endswith('.so') for n in names) and \
                not any(n.startswith('lib/arm64-v8a/') for n in names):
            raise ValueError('This app has no 64-bit ARM version')
        loader = 'lib/arm64-v8a/libopenxr_loader.so'
        if loader in names and apk.getinfo(loader).file_size > 64 << 20:
            raise ValueError('Unusual OpenXR loader')
        quest = bool({'lib/arm64-v8a/libOVRPlugin.so', 'lib/arm64-v8a/libOculusXRPlugin.so'} & names)
        return quest, build_id(apk.read(loader)) if loader in names else ''


def xr_mode(folder=Path('/var/lib/q2')):
    """True: Oculus mode, False: plain SteamVR.  Chosen in Settings; by default it follows the menu style."""
    def value(name):
        try:
            return (folder / name).read_text().strip()
        except OSError:
            return ''
    mode = value('xrmode')
    return mode == 'oculus' or mode != 'steamvr' and value('uistyle') != 'steam'


def eye_scale(file=Path('/var/lib/q2/apkscale')):
    """Size of the picture Quest apps are asked to draw, against SteamVR's; chosen in Settings."""
    try:
        value = float(file.read_text())
    except (OSError, ValueError):
        return EYE_SCALE
    return value if .5 <= value <= 1 else EYE_SCALE


def pack_eyes(number, loader, file=Path('/var/lib/q2/apk-pack-eyes')):
    """Experimental GLES workaround, only for opted-in apps with a known compatible loader."""
    if loader != PACK_EYES_LOADER:
        return False
    try:
        return str(number) in file.read_text().split()
    except (OSError, UnicodeError):
        return False


def install_layer(oculus, needed, source=HERE, target=LAYER, scale=1.0, packed=False):
    """Oculus mode: the layer offers Meta's extensions.  SteamVR mode: apps with Meta's plugin get it without them, as they
    do not start at all otherwise; every other app talks to SteamVR alone."""
    target.mkdir(exist_ok=True)
    manifest = target / 'XrApiLayer_Q2_quest.json'
    if not (oculus or needed):
        manifest.unlink(missing_ok=True)   # Lepton then leaves the layer out
        return
    shutil.copyfile(source / 'libXrApiLayer_Q2_quest.so', target / 'libXrApiLayer_Q2_quest.so')
    data = json.loads((source / manifest.name).read_text())
    if not oculus:
        data['api_layer'].pop('instance_extensions', None)
    data['q2_eye_scale'] = scale   # not part of the format: the layer reads it, the loader does not mind
    data['q2_pack_eyes'] = packed
    manifest.write_text(json.dumps(data, indent=4) + '\n')
    for name in ('libXrApiLayer_Q2_quest.so', manifest.name):
        (target / name).chmod(0o644)


def app_id(path):
    path = Path(path)
    # Files can open an already staged APK. Hashing "game" here would
    # give every staged title the same Android data directory.
    if path.name == 'game.apk' and path.parent.parent == HOME / 'Applications':
        match = re.fullmatch(r'q2-([0-9]{10})', path.parent.name)
        if match and 0x80000000 <= int(match[1]) <= 0xffffffff:
            return int(match[1])
    return zlib.crc32(path.stem.encode()) | 0x80000000   # the range Steam uses for non-Steam games


def limits(text):
    """Steam's own resource limits; the container needs them."""
    out = []
    for row, name in (('Max nice priority', 'NICE'), ('Max realtime priority', 'RTPRIO'), ('Max open files', 'NOFILE'),
                      ('Max locked memory', 'MEMLOCK'), ('Max processes', 'NPROC')):
        found = re.search(rf'^{row} +\S+ +(\S+)', text, re.M)
        if found:
            out += ['-p', f'Limit{name}={found[1].replace("unlimited", "infinity")}']
    return out


def command(apk, folder, number, quest, loader, steam_env, steam_limits):
    env = {'HOME': HOME, 'USER': 'steamos', 'TERM': 'dumb', 'LANG': 'C.UTF-8', 'XDG_RUNTIME_DIR': '/run/user/1000',
           'SteamAppId': number, 'SteamGameId': number, 'STEAM_COMPAT_INSTALL_PATH': folder,
           'STEAM_COMPAT_DATA_PATH': STEAM / f'steamapps/compatdata/{number}',
           'STEAM_COMPAT_SHADER_PATH': STEAM / f'steamapps/shadercache/{number}',
           'STEAM_COMPAT_CLIENT_INSTALL_PATH': STEAM, 'STEAM_COMPAT_LIBRARY_PATHS': STEAM / 'steamapps'}
    env |= {k: steam_env[k] for k in ('DISPLAY', 'DBUS_SESSION_BUS_ADDRESS') if k in steam_env}
    if quest:
        env |= {'LEPTON_Q2_MODEL': 'Quest 2', 'LEPTON_Q2_MANUFACTURER': 'Oculus'}
    if loader:
        env['LEPTON_Q2_XRLOADER'] = loader
    return ['systemd-run', '--unit=' + UNIT, '--collect', '-p', 'User=steamos', '-p', 'Group=steamos', '-p', 'Delegate=yes',
            '-p', 'KillMode=mixed', '-p', 'CPUAffinity=0-4 6',   # keep 5 available for tracking, 7 for SteamVR
            '-p', 'TimeoutStopSec=25', *steam_limits,
            *(x for k, v in env.items() for x in ('-E', f'{k}={v}')),
            '/bin/bash', '-c', WRAPPER, str(LEPTON), 'waitforexitandrun', '--', str(apk)]


def stamp(path):
    st = path.stat()
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def stage(path, dest, cache):
    """Skip the full byte comparison only while both files remain unchanged."""
    source = stamp(path)
    try:
        cached = json.loads(cache.read_text())
        dest_stamp = stamp(dest)
        if cached == [source, dest_stamp] and stamp(path) == source and stamp(dest) == dest_stamp:
            return
    except (OSError, ValueError):
        pass
    if sp.run([*AS_USER, 'cmp', '-s', str(path), str(dest)]).returncode:
        sp.run([*AS_USER, 'cp', '--reflink=auto', str(path), str(dest)], check=True)
    if stamp(path) != source:
        raise RuntimeError('APK changed during startup')
    try:
        cache.write_text(json.dumps([source, stamp(dest)]))
    except OSError:
        pass


def launch(path):
    path = Path(path).resolve(strict=True)
    if path.suffix.lower() != '.apk' or HOME not in path.parents or not path.is_file():
        raise ValueError('Choose an .apk file in the home folder')
    if not LEPTON.exists():
        raise RuntimeError('Install "Lepton Development" from your Steam library first')
    # the user's file is only read as that user
    out = sp.run([*AS_USER, sys.executable, '-B', __file__, '--inspect', str(path)], text=True, capture_output=True)
    found = re.fullmatch(r'([01]) ([0-9a-f]{0,64})\n', out.stdout)
    if out.returncode or not found:
        raise ValueError(out.stderr.strip()[-200:] or 'Could not read this app')
    steam = sp.run(['pgrep', '-ox', 'steam'], text=True, capture_output=True).stdout.strip()
    if not steam:
        raise RuntimeError('Steam is not running')
    oculus = xr_mode()
    print('OpenXR:', 'Oculus mode' if oculus else 'SteamVR mode', flush=True)
    number = app_id(path)
    folder = HOME / 'Applications' / f'q2-{number}'
    sp.run(['systemctl', 'stop', UNIT], stderr=sp.DEVNULL)
    sp.run(['systemctl', 'reset-failed', UNIT], stderr=sp.DEVNULL)
    install_layer(oculus, found[1] == '1', scale=eye_scale(), packed=pack_eyes(number, found[2]))
    # Steam replaces Lepton's scripts when it updates it; the port's edits otherwise come back only at the next boot
    sp.run(['bash', str(HERE / 'lepton-patch.sh')], check=True)
    sp.run([*AS_USER, 'mkdir', '-p', str(folder), *(str(STEAM / f'steamapps/{d}/{number}') for d in ('compatdata', 'shadercache'))],
           check=True)
    stage(path, folder / 'game.apk', Path('/var/lib/q2') / f'apk-{number}.json')
    env = dict(x.split('=', 1) for x in Path(f'/proc/{steam}/environ').read_bytes().decode(errors='replace').split('\0') if '=' in x)
    sp.run(command(folder / 'game.apk', folder, number, oculus or found[1] == '1', found[2], env,
                   limits(Path(f'/proc/{steam}/limits').read_text())), check=True)


def take_request():
    fd = os.open(REQUEST, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        return os.read(fd, 4096).decode().strip()
    finally:
        os.close(fd)
        os.unlink(REQUEST)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('apk', nargs='?')
    parser.add_argument('--inspect', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.inspect:
        quest, loader = inspect_apk(args.apk)
        print(int(quest), loader)
        return
    if 'androidboot.hardware=hollywood' not in Path('/proc/cmdline').read_text().split() or os.getuid():
        parser.error('Run as root on a Quest 2')
    ERROR.unlink(missing_ok=True)
    try:
        launch(args.apk or take_request())
    except (ValueError, RuntimeError, OSError, zipfile.BadZipFile, sp.SubprocessError) as error:
        ERROR.write_text('Could not start it' if isinstance(error, sp.SubprocessError) else str(error))
        raise


if __name__ == '__main__':
    try:
        main()
    except (ValueError, RuntimeError, OSError, zipfile.BadZipFile, sp.SubprocessError) as error:
        raise SystemExit(str(error))
