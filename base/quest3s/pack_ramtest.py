#!/usr/bin/env python3
"""Make the Quest 3S RAM test image: 3S kernel + this port's Alpine ramdisk + quest3s/init-ramtest.

usage: pack_ramtest.py --stock boot.img --base boot_steamos_desk204_phaseb4_caps_mmu.img --out boot_q3s_ramtest.img
                       [--kernel Image --modules q3smodules.tar.gz] [--firmware <vendor/firmware>] [--add files.tar.gz]...
                       [--steamos q3nbd --base boot_steamos_usb.img [--storage look|copy|run]]

For `fastboot boot` only, never flash it (but see --storage run). The drivers come from the vendor_boot partition on the headset, so
--stock has to be the boot image of the firmware that is installed. With --kernel and --modules (both from one run of
build-quest3s-kernel.yml) our own kernel and drivers take the place of the stock ones.
--steamos makes the image that starts SteamOS from the PC (tools/q3s_serve.py). It takes the compiled quest3s/q3nbd.c, and
--base is then the port's USB image, whose whole ramdisk is used. Everything the port calls q2 is called q3s there (rename()).
--storage is for SteamOS on the headset's own storage (quest3s/storage.sh). look: only reads it. copy: ERASES Quest OS's apps and
data and puts SteamOS's disk there. run: starts that one, without a PC; storage.sh can write this image to the boot partition.
--firmware adds the GPU's files from the stock vendor partition, --add unpacks an archive (q3sgputest.tar.gz) over the root.
"""
import argparse, glob, gzip, io, os, re, struct, sys, tarfile, zlib

PAGE = 4096
up = lambda n: (n + PAGE - 1) // PAGE * PAGE

# Names that stay q2, because a compiled program or a file changed on the disk earlier has them (docs/Quest3S-Drivers.md).
KEEP = rb"""
    /dev/shm/q2 | /dev/q2kgsl | /run/user/1000/q2-set | /run/q2(?: kms-vr\.sock | kms\.taken | headtrack\.pid | metactl )   # shared with programs
  | (?<![\w.])q2(?: hmd | vrdisplay | vrbsem | vr_Get | gltrace | quest | camcalib\.txt | props )   # SteamVR driver, layers, Meta's tracker
  | (?<![\w.])q2(?: -turnip | gputest | rgb | msm | _dfps_ppm )   # Mesa, a shader, the kernel
  | \bopt/q2[\w./-]*         # Mesa looks for its files here
  | (?<![a-z])/q2(?![\w.-])  # a folder in the container of Meta's tracker
  | (?<=[#]\ )q2: | (?<=')q2:   # marks in Lepton's files and fstab: without them the port takes its own version for Valve's
"""
RULE = re.compile(rb"(" + KEEP + rb") | (?<![\w.])(?: q2 | (\[q\])2 )", re.X)
TEXTS = (   # right on a Quest 2, wrong here
    (b"hostname quest2", b"hostname quest3s"),
    (b"type on the USB keyboard", b"type in the window on the PC (tools/q3s_remote.py)"),
    (b"oculus_quest2_controller_", b"oculus_quest_plus_controller_"),   # SteamVR's own model of the 3S's controllers
    (b"oculus_quest2_q2_", b"oculus_quest_plus_q3s_"),   # the copy whose sticks and buttons move (settings.py makes it)
    (b"Display (splash fb): 1920x3664 (qscreen)", b"Panel: 1920x3664"),
    # gamescope knows Steam's own windows by the program's name, "steamwebhelper". The port calls the program "steamwebhelper.q2real" and
    # puts a script in its place, so gamescope made the VR keyboard's window as big as the screen, and no beam reached the delete key.
    # Here the program keeps its name, and Valve's steamwebhelper.sh, which starts it, starts the port's script.
    (b"""if [ -f "$WH.q2real" ] && ! grep -q 'q3swrap299' "$WH" 2>/dev/null && [ "$(head -c 4 "$WH" | od -An -c | tr -d ' ')" != '177ELF' ]; then rm -f "$WH"; cp -p "$WH.q2real" "$WH"; fi""",
     b"""if [ -f "$WH.q2real" ]; then if [ "$(head -c 4 "$WH" | od -An -c | tr -d ' ')" = '177ELF' ]; then rm -f "$WH.q2real"; else mv -f "$WH.q2real" "$WH"; fi; fi"""),
    (b"""  mv -f "$WH" "$WH.q2real"\n  cat > "$WH" <<'WRAP'\n""",
     b"""  sed -i 's|/steamwebhelper "|/steamwebhelper-q3s "|' "$WH.sh"; grep -q -- '-q3s "' "$WH.sh" || L "steamwebhelper.sh is another one: Steam runs without our settings"\n  cat > "$WH-q3s" <<'WRAP'\n"""),
    (b"""  chmod 755 "$WH"; chown "$UIDN:$GIDN" "$WH"\n""", b"""  chmod 755 "$WH-q3s"; chown "$UIDN:$GIDN" "$WH-q3s"\n"""),
    (b"steamwebhelper.q2rea[l]", b"arm64/steamwebhelpe[r]"),
    (b"steamwebhelper.q2real", b"steamwebhelper"),
    (b"(name in ('qpnp_pon', 'gpio-keys') or 'pon' in name)", b"name in ('gpio-keys', 'pmic_pwrkey', 'pmic_resin')"),   # sleep mode: the buttons that end it
)

DRIVER = (   # the names SteamVR shows; compiled, so a new one can not be longer
    (b"Quest 2 Touch (Left)", b"Touch Plus (Left)"),
    (b"Quest 2 Touch (Right)", b"Touch Plus (Right)"),
    (b"Quest 2 (SteamOS)", b"Quest 3S SteamOS"),
)


def driver(data):
    for old, new in DRIVER:
        assert data.count(old + b"\0") == 1, f"driver_q2hmd.so: {old} is not there once"
        data = data.replace(old + b"\0", new.ljust(len(old) + 1, b"\0"))
    return data


def rename(data):
    """The port's text for the Quest 3S: a word that starts with q2 starts with q3s, "Quest 2" outside comments is "Quest 3S"."""
    data = RULE.sub(lambda m: m[1] or (m[2] or b"q") + b"3s", data)
    for old, new in TEXTS:
        data = data.replace(old, new)
    return re.sub(rb'(?m)^([^#\n]*)(?<!Meta )(?<!-q ")(Quest ?)2\b(?! CPU)', rb"\1\g<2>3S", data)


def newc(name, data, mode, ino):
    nm = name.encode() + b"\0"
    out = b"070701" + b"".join(b"%08X" % v for v in (ino, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(nm), 0)) + nm
    out += b"\0" * (-len(out) % 4) + data
    return out + b"\0" * (-len(data) % 4)


def cpio(x):
    """The files of an archive that newc() made, or cpio -H newc, as (name, data, mode)."""
    i = 0
    while True:
        mode, size, nlen = (int(x[i + o:i + o + 8], 16) for o in (14, 54, 94))
        name = x[i + 110:i + 109 + nlen].decode()
        i += (110 + nlen + 3) // 4 * 4
        if name == "TRAILER!!!":
            return
        yield name, x[i:i + size], mode
        i += (size + 3) // 4 * 4


def alpine(base):
    """The ramdisk of the Quest 2 base image: its first archive (Alpine) and the ones after it (the port's tools)."""
    assert base[:8] == b"ANDROID!" and struct.unpack_from("<I", base, 40)[0] == 2, "--base: not the Quest 2 base image"
    ksz, rsz = struct.unpack_from("<I", base, 8)[0], struct.unpack_from("<I", base, 16)[0]
    rd = base[PAGE + up(ksz):][:rsz]
    z = zlib.decompressobj(31)
    assert z.decompress(rd)[:6] == b"070701", "--base: ramdisk is not a cpio archive"
    return rd[:len(rd) - len(z.unused_data)], z.unused_data


def tools(archives):
    """The port's tools with their 3S names. A later archive replaces files of the ones before it. Names inside its .tar.gz files stay."""
    out = {}
    while archives := archives.lstrip(b"\0"):
        z = zlib.decompressobj(31)
        for name, data, mode in cpio(z.decompress(archives)):
            out[rename(b"/" + name.encode())[1:].decode()] = driver(data) if name.endswith("/driver_q2hmd.so") else data if b"\0" in data else rename(data), mode
        archives = z.unused_data
    out.pop("init", None)   # an older one of the port
    return [(n, *f) for n, f in out.items()]


def built(image, modules):
    """Our kernel and its drivers as [(path, data, mode)]; they have to be from the same build."""
    kernel = open(image, "rb").read()
    with tarfile.open(modules) as t:
        ko = [("lib/modules/" + os.path.basename(m.name), t.extractfile(m).read(), 0o100644) for m in t if m.isfile() and m.name.endswith(".ko")]
    ver = re.search(rb"Linux version (\d\S+)", kernel).group(1)
    odd = [n for n, d, _ in ko if b"vermagic=" + ver + b" " not in d]
    assert ko and not odd, f"--modules: not built for {ver.decode()}: {odd[:5]}"
    return kernel, ko


def gpu_firmware(d):
    fw = sorted(glob.glob(os.path.join(d, "a740v3_*")) + glob.glob(os.path.join(d, "gmu_gen70200.bin")))
    assert len(fw) >= 6, "--firmware: the Adreno 740v3 files are not there"
    return [("lib/firmware", b"", 0o40755)] + [("lib/firmware/" + os.path.basename(f), open(f, "rb").read(), 0o100644) for f in fw]


def unpacked(path):
    out = []
    with tarfile.open(path) as t:
        for m in t:
            n = os.path.normpath(m.name).replace("\\", "/")
            assert not n.startswith(("/", "..")), f"--add: {m.name}"
            if m.isdir() and n != ".":
                out.append((n, b"", 0o40755))
            elif m.issym():
                out.append((n, m.linkname.encode(), 0o120777))
            elif m.isfile() or m.islnk():
                out.append((n, t.extractfile(m).read(), 0o100000 | m.mode))
    return out


# --base is an old release of the port. These are the repository's, as in the Quest 2's images (repack-init.yml).
CURRENT = {"usr/share/q3svr/driver_q2hmd.so": "driver_q2hmd.so", "usr/share/q3svr/libq2vrdisplay.so": "libq2vrdisplay.so",
           "usr/share/q3sgpu.tar.gz": "q2gpu.tar.gz", "usr/share/q3sgpu-android.tar.gz": "q2gpu-android.tar.gz"}


def apps():
    """tools/q2apps (settings page, Quest-style menu, Android apps) with the 3S's names."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
    import q2apps_bundle
    raw = io.BytesIO()
    with tarfile.open(fileobj=io.BytesIO(q2apps_bundle.bundle())) as old, tarfile.open(fileobj=raw, mode="w", format=tarfile.USTAR_FORMAT) as new:
        for i in old:
            data = old.extractfile(i).read() if i.isfile() else b""
            if i.name.endswith("/q2update.py"):   # it writes boot_a
                data = b"#!/usr/bin/python3\nraise SystemExit('q3supdate is not for the Quest 3S: start a new image from the PC')\n"
            i.name = rename(b"/" + i.name.encode())[1:].decode()
            data = data if b"\0" in data else rename(data)
            i.size = len(data)
            new.addfile(i, io.BytesIO(data))
    return gzip.compress(raw.getvalue(), 9, mtime=0)


def steamos(q3nbd):
    here = os.path.dirname(os.path.abspath(__file__))
    port = os.path.join(here, "..", "image")
    text = lambda *f: open(os.path.join(*f), "rb").read().replace(b"\r\n", b"\n")
    return [("lib/modules/modules.load.late", text(here, "modules.load.late"), 0o100644), ("bin/q3nbd", open(q3nbd, "rb").read(), 0o100755), ("etc/q3s", text(here, "steamos-root.sh"), 0o100644),
            ("etc/q3s-watch", text(here, "disk-watch.sh"), 0o100755), ("etc/q3s-sound", text(here, "sound.sh"), 0o100755),
            ("etc/q3s-hardware", text(here, "hardware.sh"), 0o100755), ("etc/q3s-remote", text(here, "remote.py"), 0o100755),
            ("etc/q3s-check", text(here, "check.py"), 0o100755), ("etc/q3s-storage", text(here, "storage.sh"), 0o100755), ("etc/q3s-adb", text(here, "adb.sh"), 0o100755), ("etc/q3s-wear", text(here, "wear.py"), 0o100755),
            ("usr/share/q3svr/q3sapps.tar.gz", apps(), 0o100644), ("init.q3s", rename(text(port, "src", "init", "init")), 0o100755),
            *((n, driver(d) if n.endswith("/driver_q2hmd.so") else d, 0o100644) for n, d in ((n, open(os.path.join(port, "prebuilt", f), "rb").read()) for n, f in CURRENT.items()))]


def pack(stock, base, init, kernel=None, extra=(), os_=False, storage=None):
    assert stock[:8] == b"ANDROID!" and struct.unpack_from("<I", stock, 40)[0] == 4, "--stock: not a header v4 boot image"
    ksz = struct.unpack_from("<I", stock, 8)[0]
    kernel = kernel or stock[PAGE:PAGE + ksz]
    assert kernel[56:60] == b"ARMd", "no arm64 kernel in it"
    # The bootloader puts this right behind vendor_boot's LZ4 ramdisk, and the kernel reads on into it as if it were the
    # next LZ4 block. A zero length ends that stream; the kernel then skips the zeros and finds the gzip archives.
    # Files with the same name replace the ones from vendor_boot, so our drivers go where the stock ones are.
    linux, port = alpine(base)
    files = {n: (d, m) for n, d, m in [("init", init, 0o100755), *(tools(port) if os_ else ()), *extra]}
    files = b"".join(newc(n, d, m, 0x7001 + i) for i, (n, (d, m)) in enumerate(files.items()))
    files += newc("TRAILER!!!", b"", 0, 0)
    if storage:   # with gzip it is bigger than the partition
        import zstandard
        files = zstandard.ZstdCompressor(level=19, threads=-1).compress(files)
    else:
        files = gzip.compress(files, 6, mtime=0)
    rd = b"\0" * 4 + linux + files
    hdr = bytearray(stock[:PAGE])
    struct.pack_into("<II", hdr, 8, len(kernel), len(rd))
    # q3s_gpudcvs=1: the GPU picks its speed (that crashed a Quest 2)
    # q3s_mon=75: the desktop is 2 x 37 degrees wide
    cmd = b"panic=10 loglevel=7" + (b" printk.devkmsg=on systemd.log_target=kmsg q3s_rootdev=nbd0 q3s_gpudcvs=1 q3s_mon=75" if os_ else b"")
    if storage:
        cmd = (cmd.replace(b"nbd0", b"userdata") if storage == "run" else cmd) + b" q3s_storage=" + storage.encode()
    hdr[44:44 + 1536] = cmd.ljust(1536, b"\0")
    struct.pack_into("<I", hdr, 1580, 0)   # no boot signature
    img = bytes(hdr) + kernel.ljust(up(len(kernel)), b"\0") + rd.ljust(up(len(rd)), b"\0")
    assert storage != "run" or len(img) <= 96 << 20, f"{len(img)} bytes do not fit into the boot partition"
    return img


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stock", required=True)
    ap.add_argument("--base", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--kernel")
    ap.add_argument("--modules")
    ap.add_argument("--firmware")
    ap.add_argument("--add", action="append", default=[])
    ap.add_argument("--steamos", metavar="q3nbd")
    ap.add_argument("--storage", choices=("look", "copy", "run"))
    a = ap.parse_args()
    if a.storage and not a.steamos:
        ap.error("--storage needs --steamos")
    if bool(a.kernel) != bool(a.modules):
        ap.error("--kernel and --modules go together")
    init = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "init-ramtest"), "rb").read().replace(b"\r\n", b"\n")
    kernel, extra = built(a.kernel, a.modules) if a.kernel else (None, [])
    extra += (gpu_firmware(a.firmware) if a.firmware else []) + [f for t in a.add for f in unpacked(t)]
    extra += steamos(a.steamos) if a.steamos else []
    img = pack(open(a.stock, "rb").read(), open(a.base, "rb").read(), init, kernel, extra, bool(a.steamos), a.storage)
    with open(a.out, "wb") as f:
        f.write(img)
    print(f"{a.out}: {len(img)} bytes - RAM only: fastboot boot {a.out}")
