import argparse
import gzip
import struct
import sys
import time
import zlib

from common import ROOT

PAGE = 4096
FIRMWARE = ROOT / "firmware"
LENSES = ROOT / "lens-alignment.txt"
DEFAULT = (144, 21.0)
REQUIRED = {"console": (), "steamos": ("a740v3_sqe.fw", "gmu_gen70200.bin")}
COMMAND = {
    "console": "panic=10 loglevel=7 quest3_steamos=console",
    "steamos": "panic=10 loglevel=7 printk.devkmsg=on systemd.log_target=kmsg q3s_rootdev=nbd0 q3s_minutes=1440 q3s_gpudcvs=1 q3s_mon=60 quest3_steamos=steamos",
}


def alignment(text):
    shift, tilt = text.split()
    shift, tilt = int(shift), float(tilt)
    if not (-500 <= shift <= 500 and -45 <= tilt <= 45):
        raise ValueError(text)
    return shift, tilt


def lenses():
    try:
        return alignment(LENSES.read_text())
    except (OSError, ValueError):
        return DEFAULT


def part(name):
    pieces = sorted((ROOT / "parts").glob(name + ".*"))
    if not pieces:
        sys.exit(f"parts/{name} is missing")
    return b"".join(p.read_bytes() for p in pieces)


def padded(data):
    return data + b"\0" * (-len(data) % PAGE)


def newc(name, data, mode, inode):
    label = name.encode() + b"\0"
    head = b"070701" + b"".join(b"%08X" % v for v in (inode, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(label), 0))
    out = head + label
    out += b"\0" * (-len(out) % 4) + data
    return out + b"\0" * (-len(data) % 4)


def firmware_archive():
    files = sorted(p for p in FIRMWARE.rglob("*") if p.is_file()) if FIRMWARE.is_dir() else []
    if not files:
        return b"", []
    names = [p.relative_to(FIRMWARE).as_posix() for p in files]
    folders = sorted({"lib/firmware"} | {f"lib/firmware/{'/'.join(n.split('/')[:i])}" for n in names for i in range(1, n.count("/") + 1)})
    out, inode = b"", 0x9001
    for folder in folders:
        out += newc(folder, b"", 0o40755, inode)
        inode += 1
    for name, path in zip(names, files):
        out += newc("lib/firmware/" + name, path.read_bytes(), 0o100644, inode)
        inode += 1
    return gzip.compress(out + newc("TRAILER!!!", b"", 0, 0), 6, mtime=0), names


def header(kernel, ramdisk, command, android=(14, 0, 0), patch=(2026, 11)):
    version = (android[0] << 14 | android[1] << 7 | android[2]) << 11 | (patch[0] - 2000) << 4 | patch[1]
    head = bytearray(PAGE)
    head[:8] = b"ANDROID!"
    struct.pack_into("<4I", head, 8, len(kernel), len(ramdisk), version, 1584)
    struct.pack_into("<I", head, 40, 4)
    text = command.encode()
    if len(text) >= 1536:
        sys.exit("kernel command line is too long")
    head[44:44 + len(text)] = text
    return bytes(head)


def build(kind, basic=False, desktop=False, log=False):
    kernel = gzip.decompress(part("kernel.gz"))
    if kernel[56:60] != b"ARMd":
        sys.exit("parts/kernel.gz is not an arm64 kernel")
    firmware, names = firmware_archive()
    missing = [n for n in REQUIRED[kind] if n not in names]
    if missing:
        sys.exit(f"firmware/ lacks {', '.join(missing)}. Run 2-get-firmware.bat first.")
    if kind == "steamos" and not any(n.startswith("qca6490/") for n in names):
        print("No Wi-Fi firmware: Wi-Fi stays off. Run 2-get-firmware.bat again to add it.")
    ramdisk = b"\0" * 4 + part("alpine.gz") + part("console.gz") + (part("steamos.gz") if kind == "steamos" else b"") + firmware
    image = header(kernel, ramdisk, "{} quest3_shift={} quest3_tilt={:.1f} quest3_time={}".format(COMMAND[kind], *lenses(), int(time.time())) + (" quest3_basic=1" if basic else "") + (" q3s_vrauto=0" if desktop and kind == "steamos" else "") + (" quest3_log=1" if log and kind == "steamos" else "")) + padded(kernel) + padded(ramdisk)
    out = ROOT / f"ram-only-{kind}.img"
    out.write_bytes(image)
    print(f"{out.name}: {len(image) / 2**20:.1f} MiB, {len(names)} firmware files")
    return out


def check(path):
    data = path.read_bytes()
    kernel, ramdisk = struct.unpack_from("<2I", data, 8)
    if data[:8] != b"ANDROID!" or struct.unpack_from("<I", data, 40)[0] != 4 or b"quest3_steamos=" not in data[44:1580]:
        sys.exit(f"{path.name} was not made by this project")
    start = PAGE + (kernel + PAGE - 1) // PAGE * PAGE
    rest = data[start:start + ramdisk]
    if len(rest) != ramdisk or rest[:4] != b"\0" * 4:
        sys.exit(f"{path.name} is damaged")
    rest = rest[4:]
    while rest:
        z = zlib.decompressobj(31)
        if not z.decompress(rest).startswith(b"070701") or not z.eof:
            sys.exit(f"{path.name} is damaged")
        rest = z.unused_data
    return len(data)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=sorted(COMMAND))
    check(build(ap.parse_args().kind))
