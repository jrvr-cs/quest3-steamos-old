import gzip
import io
import re
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import zlib
from pathlib import Path

sys.dont_write_bytecode = True
PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT / "tools"))
import boot
import common
import make_image


def entries(blob):
    out, at = {}, 0
    while True:
        mode, size, length = (int(blob[at + o:at + o + 8], 16) for o in (14, 54, 94))
        name = blob[at + 110:at + 109 + length].decode()
        at += (110 + length + 3) // 4 * 4
        if name == "TRAILER!!!":
            return out
        out[name] = blob[at:at + size], mode
        at += (size + 3) // 4 * 4


def ramdisk(image):
    data = image.read_bytes()
    kernel, size = struct.unpack_from("<2I", data, 8)
    start = 4096 + (kernel + 4095) // 4096 * 4096
    rest = data[start:start + size]
    assert rest[:4] == b"\0" * 4
    rest, files = rest[4:], {}
    while rest:
        z = zlib.decompressobj(31)
        files.update(entries(z.decompress(rest)))
        rest = z.unused_data
    return data[4096:4096 + kernel], files


def test_images():
    with tempfile.TemporaryDirectory() as d:
        fake = Path(d)
        (fake / "a740v3_sqe.fw").write_bytes(b"x")
        (fake / "gmu_gen70200.bin").write_bytes(b"y")
        make_image.FIRMWARE = fake
        for kind in ("console", "steamos"):
            image = make_image.build(kind)
            assert make_image.check(image) == image.stat().st_size
            kernel, files = ramdisk(image)
            release = re.search(rb"Linux version (\S+)", kernel)[1]
            drivers = {n.split("/")[-1]: v[0] for n, v in files.items() if n.endswith(".ko")}
            assert len(drivers) > 250 and all(b"vermagic=" + release + b" " in v for v in drivers.values())
            assert not {"ufs_qcom.ko", "pdfu_initiator.ko", "sensorlock.ko"} & set(drivers)
            line = image.read_bytes()[44:1580].rstrip(b"\0")
            assert b" quest3_shift=144 quest3_tilt=21.0" in line
            assert abs(int(re.search(rb" quest3_time=(\d+)$", line)[1]) - time.time()) < 300
            assert "etc/quest3" in files and ("etc/q3s" in files) == (kind == "steamos")
            assert files["lib/firmware/a740v3_sqe.fw"][0] == b"x"
            for name, (body, mode) in files.items():
                if body.startswith((b"#!/bin/sh", b"#!/usr/bin/sh")):
                    done = subprocess.run(["sh", "-n"], input=body, capture_output=True)
                    assert not done.returncode, (name, done.stderr)
            for name in ("bin/q3serve", "bin/qscreen", *(["bin/q3nbd"] if kind == "steamos" else [])):
                body, mode = files[name]
                assert body[:4] == b"\x7fELF" and body[18] == 183 and mode & 0o111, name
            needs = {n: re.search(rb"\0depends=([^\0]*)", b"\0" + v)[1].decode().split(",") for n, v in drivers.items()}
            known = {n[:-3].replace("-", "_") for n in drivers}
            for name in ("msm_drm.ko", "dwc3-msm.ko", "msm_kgsl.ko", "tps65132-regulator.ko"):
                assert all(x.replace("-", "_") in known for x in needs[name] if x), (name, needs[name])
            for listed in files["etc/quest3-modules"][0].decode().split():
                assert listed in drivers, listed
            if kind == "steamos":
                late = files["lib/modules/modules.load.late"][0].decode().split()
                assert late.index("sgm62110-regulator.ko") < late.index("cnss2.ko") < late.index("wlan.ko")
                assert not [x for x in late if x not in drivers] and not [x for x in late if x.startswith(("camera", "syncboss", "meta_swd"))]
            image.unlink()


def test_alignment():
    keep = make_image.LENSES
    with tempfile.TemporaryDirectory() as d:
        make_image.LENSES = Path(d) / "s"
        assert make_image.lenses() == make_image.DEFAULT == (144, 21.0)
        for text, want in (("96 21.0\n", (96, 21.0)), ("-20 -3.5", (-20, -3.5)), ("9999 21", (144, 21.0)), ("1 nan", (144, 21.0)), ("x; reboot", (144, 21.0)), ("144", (144, 21.0))):
            make_image.LENSES.write_text(text)
            assert make_image.lenses() == want, text
    make_image.LENSES = keep


def test_console_saves_alignment():
    class Link(io.BytesIO):
        def recv(self, n):
            return self.read(n)

    def report(shift):
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w:gz") as t:
            i = tarfile.TarInfo("report/eyeshift.txt")
            i.size = len(shift)
            t.addfile(i, io.BytesIO(shift))
        return Link(raw.getvalue())

    answers = [report(b"144 21.0\n"), report(b"120 20.5\n")]
    keep = boot.send, boot.connect, make_image.LENSES
    with tempfile.TemporaryDirectory() as d:
        boot.send, boot.connect, boot.input = lambda *a: None, lambda *a: answers.pop(0), lambda text: ""
        make_image.LENSES = Path(d) / "shift"
        try:
            boot.console("fastboot", "S", None, Path(d))
            assert make_image.LENSES.read_text() == "120 20.5\n"
        finally:
            boot.send, boot.connect, make_image.LENSES = keep
            del boot.input


def test_only_ram_boot():
    calls = []
    keep, common.run = common.run, lambda cmd, timeout=30: calls.append(cmd) or (0, "")
    try:
        for bad in (("flash", "boot", "x"), ("erase", "userdata"), ("format", "x"), ("flashing", "lock"), ("oem", "x"), ("set_active", "a"), ()):
            try:
                common.fastboot("fastboot", *bad)
            except ValueError:
                continue
            raise AssertionError(bad)
        assert not calls
        common.fastboot("fastboot", "boot", "x.img", serial="S")
        assert calls == [["fastboot", "-s", "S", "boot", "x.img"]]
    finally:
        common.run = keep
    for path in (PROJECT / "tools").glob("*.py"):
        assert not re.search(r"""["'](flash|erase|flashing|set_active|format)["']""", path.read_text(encoding="utf-8")), path


def test_refuses_other_headsets():
    good = {"product": "eureka", "unlocked": "yes", "max-download-size": "0x10000000"}
    keep = boot.getvar
    try:
        for change, size, fine in (({}, 1000, True), ({"product": "panther"}, 1000, False), ({"unlocked": "no"}, 1000, False),
                                   ({"unlocked": None}, 1000, False), ({"max-download-size": "500"}, 1000, False)):
            boot.getvar = lambda tool, key, serial, v={**good, **change}: v[key]
            try:
                boot.verify("fastboot", "S", size)
                assert fine
            except SystemExit:
                assert not fine, change
    finally:
        boot.getvar = keep


def test_report():
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as t:
        for name, text in (("report/cmdline.txt", b"a=1 androidboot.serialno=SECRET b=2"), ("../../evil.txt", b"x")):
            i = tarfile.TarInfo(name)
            i.size = len(text)
            t.addfile(i, io.BytesIO(text))
    with tempfile.TemporaryDirectory() as d:
        boot.unpack_report(raw.getvalue(), Path(d))
        assert {p.name for p in Path(d).iterdir()} == {"cmdline.txt", "evil.txt"}
        assert (Path(d) / "cmdline.txt").read_text() == "a=1 androidboot.serialno=removed b=2"


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print(name, "ok")
