#!/usr/bin/env python3
"""q2update - put a new SteamOS boot image on this Quest 2 without a PC (desk-455).

  sudo q2update FILE [NAME]   FILE = the .img, or the boot-images .zip as GitHub gives it (NAME = which image in it)
  sudo q2update undo          the image from before the last update

Writes boot_a and nothing else, and only an image with the kernel and start options of the one in use: anything else
(another firmware's image, the Q1-style one, a RAM-only one) stays a job for a PC with fastboot.  The old image is kept in
/var/lib/q2/boot_a.before.  After writing, everything is read back; if it differs, the old one is put back."""
import gzip, os, re, signal, struct, sys, zipfile
from pathlib import Path
SYS, DEV, KEEP, LIMIT = Path(os.environ.get('Q2_SYS', '/sys')), Path(os.environ.get('Q2_DEV', '/dev')), Path(os.environ.get('Q2_LIB', '/var/lib/q2'), 'boot_a.before'), 100663296
def rd(p):
    try: return Path(p).read_text().strip()
    except (OSError, ValueError): return ''
def parts(b):
    """(kernel, start options, ramdisk, whole length) of an Android boot image, version 2"""
    if b[:8] != b'ANDROID!' or len(b) < 4096 or struct.unpack_from('<II', b, 36) != (4096, 2): raise ValueError('not a boot image for the Quest 2')
    ks, _, rs, _, ss = struct.unpack_from('<5I', b, 8); do, = struct.unpack_from('<I', b, 1632); dt, = struct.unpack_from('<I', b, 1648)
    al = lambda n: (n + 4095) // 4096 * 4096; r = 4096 + al(ks); n = r + al(rs) + al(ss) + al(do) + al(dt)
    if not ks or not rs or n > len(b): raise ValueError('the file is not complete')
    return b[4096:4096 + ks], b[64:576].rstrip(b'\0') + b[608:1632].rstrip(b'\0'), b[r:r + rs], n
def check(new, old):
    k, c, r, n = parts(new); K, C, _, _ = parts(old)
    if k != K: raise ValueError('it is made for another kernel than the one on this headset')
    if c != C: raise ValueError('it starts in another way than the image on this headset')
    try: d = gzip.decompress(r)            # its checksum is in it
    except (OSError, EOFError, ValueError): raise ValueError('the file is damaged')
    if b'TRAILER!!!' not in d or b'q2apps.tar.gz' not in d or b'switch_root' not in d: raise ValueError('it is not one of the SteamOS images (or older than q2update)')
    return new[:n]
def images(f, name):
    if not zipfile.is_zipfile(f): return {f.name: f.read_bytes()[:LIMIT + 1]}
    with zipfile.ZipFile(f) as z: return {i.filename: z.read(i) for i in z.infolist() if i.filename.endswith('.img') and i.file_size <= LIMIT and name in ('', i.filename)}
def boot_a():
    for u in (SYS / 'class/block').glob('*/uevent'):
        t = rd(u)
        if re.search(r'^PARTNAME=boot_a$', t, re.M):
            d = DEV / re.search(r'^DEVNAME=(\w+)$', t, re.M)[1]; return d, int(rd(u.parent / 'size')) * 512
    raise ValueError('no boot_a on this device')
def write(d, b):
    with open(d, 'r+b', buffering=0) as f:
        v = memoryview(b)
        while v: v = v[f.write(v[:1 << 20]):]
        os.fsync(f.fileno()); os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)   # read it back from the flash, not from memory
        f.seek(0); got = b''.join(iter(lambda: f.read(min(1 << 20, len(b) - f.tell())), b''))
    return got == b
def main(a):
    if not a or a[0] in ('-h', '--help'): sys.exit(__doc__)
    if os.geteuid() and 'Q2_DEV' not in os.environ: sys.exit('Run it with sudo.')
    d, size = boot_a()
    with open(d, 'rb') as f: old = f.read(min(size, LIMIT))
    old = old[:parts(old)[3]]
    if a[0] == 'undo':
        new = KEEP.read_bytes() if KEEP.exists() else sys.exit('There is no earlier image yet.')
        if parts(new)[3] != len(new) or parts(new)[0] != parts(old)[0]: sys.exit('The kept image is damaged.')
        name = 'the image from before'
    else:
        good, why = {}, {}
        for n, b in images(Path(a[0]), ''.join(a[1:2])).items():
            try: good[n] = check(b, old)
            except (ValueError, struct.error) as e: why[n] = e
        if len(good) != 1: sys.exit('\n'.join(['Nothing was changed. ' + ('More than one image fits, add the name of one:' if good else 'No image fits this headset:'), *good, *('  %s: %s' % x for x in why.items())]))
        (name, new), = good.items()
    if new == old: sys.exit('This image is already on the headset.')
    if len(new) > size: sys.exit('The image is too big.')
    P = SYS / 'class/power_supply'; level = rd(P / 'bq27z561-0/capacity') or rd(P / 'battery/capacity')
    if rd(P / 'usb/online') != '1' and not (level.isdigit() and int(level) >= 30): sys.exit('Battery %s %%: charge to 30 %% or plug the charger in first.' % (level or '?'))
    tmp = KEEP.with_suffix('.new')
    with open(tmp, 'wb') as f: f.write(old); f.flush(); os.fsync(f.fileno())
    if tmp.read_bytes() != old: sys.exit('Could not keep the old image. Nothing was changed.')
    for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP): signal.signal(s, signal.SIG_IGN)
    print('Writing', name, '- do not switch the headset off.', flush=True)
    try: ok = write(d, new)
    except OSError as e: ok = False; print(e)
    if not ok:
        try: back = write(d, old)
        except OSError: back = False
        sys.exit('It could not be written. ' + ('The old image is back.' if back else 'DO NOT RESTART: run q2update again, or flash boot_a from a PC with fastboot.'))
    os.replace(tmp, KEEP); os.sync()
    print('Done and checked. It is used from the next start. Back to the old one: sudo q2update undo')
if __name__ == '__main__':
    try: main(sys.argv[1:])
    except (ValueError, OSError, zipfile.BadZipFile) as e: sys.exit('Nothing was changed: %s' % e)
