import ctypes
import functools
import gzip
import hashlib
import io
import math
import mmap
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tarfile
import tempfile
import json
import threading
import time
import types
import zlib
from pathlib import Path

sys.dont_write_bytecode = True
PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT / "tools"))
import boot
import common
import extras
import make_image
import q3s_serve
import tracking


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
                extras = files["etc/quest3-extra-modules"][0].decode().split()
                assert "qrtr-smd.ko" in extras and "qrtr-smd.ko" in late
                assert late.index("sgm62110-regulator.ko") < late.index("cnss2.ko") < late.index("wlan.ko")
                assert not [x for x in late if x not in drivers] and not [x for x in late if x.startswith("camera")]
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


class Panel:
    PLANES = (71, 97, 100, 103)
    CRTC, CONN = 155, 34

    def __init__(self):
        self.near, self.far = socket.socketpair()
        self.ids, self.names = {}, {}
        self.state = {plane: {"CRTC_ID": 0, "CRTC_X": 0, "zpos": 0} for plane in self.PLANES}
        self.next, self.shown, self.refused, self.modesets = 200, [], 0, 0

    def props(self, fd, obj, kind=0):
        names = {self.CRTC: ("MODE_ID", "ACTIVE"), self.CONN: ("CRTC_ID",)}.get(obj, (
            "FB_ID", "CRTC_ID", "SRC_X", "SRC_Y", "SRC_W", "SRC_H", "CRTC_X", "CRTC_Y", "CRTC_W", "CRTC_H", "zpos"))
        for name in names:
            if (obj, name) not in self.ids:
                self.ids[obj, name] = 1000 + len(self.ids)
                self.names[self.ids[obj, name]] = name
        return {name: (self.ids[obj, name], 0) for name in names}

    def commit(self, data):
        flags, count, objs, counts, props, values = struct.unpack_from("<IIQQQQ", data)
        read = lambda at, n, f: struct.unpack("<%d%s" % (n, f), ctypes.string_at(at, n * struct.calcsize(f)))
        objs, counts = read(objs, count, "I"), read(counts, count, "I")
        props, values = read(props, sum(counts), "I"), read(values, sum(counts), "Q")
        new, touched, at = {k: dict(v) for k, v in self.state.items()}, set(objs), 0
        mode = False
        for obj, n in zip(objs, counts):
            for prop, value in zip(props[at:at + n], values[at:at + n]):
                assert self.ids[obj, self.names[prop]] == prop
                if obj in new:
                    new[obj][self.names[prop]] = value
                mode |= self.names[prop] == "MODE_ID"
            at += n
        assert not mode or flags & 0x400
        stages = {}
        for plane, state in new.items():
            if state["CRTC_ID"]:
                side = "none"
                if self.CONN in touched and plane in touched:
                    side = "right" if state["CRTC_X"] >= 2064 else "left"
                stages.setdefault((state["zpos"], side), []).append(plane)
        if any(len(planes) > 2 for planes in stages.values()):
            self.refused += 1
            raise OSError(22, "Invalid argument")
        if flags & 0x100:
            return
        self.state = new
        self.modesets += mode
        self.shown.append({new[plane].get("FB_ID") for plane in self.PLANES})
        if flags & 1:
            self.far.sendall(struct.pack("<IIQIIII", 2, 32, 0, 1, 0, 0, self.CRTC))

    def ioctl(self, fd, request, data=0, change=True):
        number = request & 0xFF
        if number == 0xB2:
            height, width = struct.unpack_from("<II", data)
            self.next += 1
            struct.pack_into("<IIQ", data, 16, self.next, width * 4, width * 4 * height)
        elif number == 0xB8:
            self.next += 1
            struct.pack_into("<I", data, 0, self.next)
        elif number == 0xBD:
            struct.pack_into("<I", data, 12, 9)
        elif number == 0x2D:
            struct.pack_into("<i", data, 8, os.memfd_create("buffer"))
        elif number == 0xBC:
            self.commit(bytes(data))
        return 0


@functools.lru_cache
def steamos_files():
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "a740v3_sqe.fw").write_bytes(b"x")
        (Path(d) / "gmu_gen70200.bin").write_bytes(b"y")
        make_image.FIRMWARE = Path(d)
        return ramdisk(make_image.build("steamos"))[1]


def display_service():
    blobs = steamos_files()
    for blob, _ in blobs.values():
        text = blob.decode("utf-8", "replace") if b"kms <<'" in blob else ""
        found = re.search(r"/usr/bin/q3skms <<'(\w+)'\n", text)
        if found:
            return text[found.end():text.index("\n" + found[1] + "\n", found.end()) + 1]
    raise AssertionError("no display service in the image")


def run_display_service(source, room):
    panel = Panel()
    for old, new in (("/opt/q3s/", room + "/"), ("/etc/q3s", room + "/quest3"), ("/run/", room + "/"),
                     ("/var/log/q3s", room + "/log"), ("'/dev/kmsg', 'w'", "'" + room + "/kmsg', 'a'"),
                     ("mlockall(7)", "getpid()")):
        source = source.replace(old, new)
    Path(room, "quest3").write_text("")
    Path(room, "q3skms.go").write_text("")
    space = {"__name__": "service"}
    exec(compile(source.replace("\nmain()\n", "\n"), "q3skms", "exec"), space)
    space["getprops"] = panel.props
    space["fcntl"] = types.SimpleNamespace(ioctl=panel.ioctl)
    space["mmap"] = types.SimpleNamespace(mmap=lambda *a, **k: bytearray(16), MAP_SHARED=1, PROT_READ=1, PROT_WRITE=2)
    mode = {"hdisplay": 4128, "vdisplay": 2208, "vrefresh": 90, "vtotal": 2300, "name": "4128x2208x90vid"}
    info = {"crtcs": [panel.CRTC], "crtcmode": {}, "cons": [{"id": panel.CONN, "conn": 1, "modes": [mode], "modes_raw": bytes(68)}],
            "planes": [{"id": plane, "poss": 1, "props": panel.props(0, plane)} for plane in panel.PLANES]}
    real = subprocess.run
    subprocess.run = lambda *a, **k: types.SimpleNamespace(returncode=1, stdout=b"")
    try:
        threading.Thread(target=space["serve"], args=(panel.near.fileno(), info), daemon=True).start()
        path = Path(room, "q2kms-vr.sock")
        for _ in range(100):
            if path.exists():
                break
            time.sleep(0.05)
        time.sleep(0.2)
        client = socket.socket(socket.AF_UNIX)
        client.settimeout(5)
        client.connect(str(path))
        client.sendall(b"SIZE 4128 2208 DESKTOP\n")
        answer, buffers, _, _ = socket.recv_fds(client, 256, 8)
        frames = []
        if answer.startswith(b"VRBUF"):
            for frame in (0, 1, 2, 3, 0):
                client.sendall(b"F %d\n" % frame)
                frames.append(client.recv(100).split()[:2])
    finally:
        subprocess.run = real
    return panel, answer, len(buffers), frames, Path(room, "kmsg").read_text()


def test_display_service():
    source = display_service()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as room:
        old = source.replace("if quest3: ALWAYS[", "if False: ALWAYS[")
        assert old != source
        panel, answer, buffers, frames, log = run_display_service(old, room)
        assert answer == b"NOVR\n" and panel.refused and panel.modesets == 1
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as room:
        panel, answer, buffers, frames, log = run_display_service(source, room)
        assert answer.startswith(b"VRBUF 4 4128 2208 16512 ") and buffers == 4, answer
        assert frames == [[b"D", b"%d" % n] for n in (0, 1, 2, 3, 0)], frames
        assert panel.refused == 0 and panel.modesets == 1
        assert all(len(shown) == 1 for shown in panel.shown)
        assert "desktop display connected: 4128x2208 on planes 71+97+100+103" in log


def installed(name):
    text = steamos_files()["init.q3s"][0].decode("utf-8", "replace")
    found = re.search(r"/usr/bin/" + name + r"\"? <<'(\w+)'\n", text)
    return text[found.end():text.index("\n" + found[1] + "\n", found.end()) + 1]


def program_file(name):
    space = {"__name__": name}
    exec(compile((PROJECT / "port" / name).read_text(), name, "exec"), space)
    return space


def elf(*libraries, extra=b""):
    strings = b"\0" + b"".join(n.encode() + b"\0" for n in libraries)
    offsets = [1 + sum(len(n) + 1 for n in libraries[:i]) for i in range(len(libraries))]
    dynamic = b"".join(struct.pack("<QQ", 1, o) for o in offsets) + struct.pack("<QQ", 5, 0x1000 + 176) + bytes(16)
    head = b"\x7fELF\x02" + bytes(27) + struct.pack("<Q", 64) + bytes(14) + struct.pack("<HH", 56, 2)
    head = head.ljust(64, b"\0")
    size = 176 + len(strings) + len(dynamic)
    head += struct.pack("<IIQQQQQQ", 1, 5, 0, 0x1000, 0, size, size, 4096)
    head += struct.pack("<IIQQQQQQ", 2, 4, 176 + len(strings), 0, 0, len(dynamic), 0, 8)
    return head + strings + dynamic + b"\0" + extra


class FakeHeadset:
    def __init__(self, files):
        self.all = files

    def files(self, places, depth=9):
        return [p for p in self.all for place in places.split() if p.startswith(place + "/") and p[len(place) + 1:].count("/") < depth]

    def shell(self, command):
        return "\n".join(p for p in command.split() if p in self.all)

    def read(self, path):
        return self.all[path]


def test_extras_collection():
    files = {
        "/vendor/bin/pd-mapper": elf("libc.so"), "/vendor/bin/audioadsprpcd": elf("libadsprpc.so"), "/system/bin/tinymix": elf("libtinyalsa.so"),
        "/system/bin/linker64": b"linker", "/vendor/lib64/libagm.so": elf("libar-gsl.so", "libutils.so", extra=b"libats.so\0"),
        "/vendor/lib64/libar-gsl.so": elf("libc.so"), "/vendor/lib64/libats.so": elf(), "/vendor/lib64/libadsprpc.so": elf("libmissing.so"),
        "/vendor/lib64/libunrelated.so": elf(), "/system/lib64/libtinyalsa.so": elf("libc.so"), "/system/lib64/libutils.so": b"system",
        "/apex/com.android.vndk.v34/lib64/libutils.so": b"vndk", "/apex/com.android.runtime/lib64/bionic/libc.so": elf("libdl_android.so"),
        "/vendor/etc/acdbdata/card/a.acdb": b"a", "/vendor/etc/usecaseKvManager.xml": b"k", "/vendor/etc/other.xml": b"o",
        "/vendor/lib/rfsa/adsp/xra_render_capi.so": b"x", "/vendor/lib/rfsa/adsp/xra_resources/one.bin": b"r",
        "/vendor/firmware/adsp.mdt": b"m", "/vendor/firmware/adsp.b00": b"0", "/vendor/firmware/adspr.jsn": b"j", "/vendor/firmware/battmgr.jsn": b"b",
        "/vendor/firmware/ovrfwupdate64.mbn": b"never", "/vendor/firmware/syncboss.bin": b"never", "/vendor/firmware/cdsp.b00": b"no"}
    said = []
    got = extras.collect(FakeHeadset(files), said.append)
    assert got["android/system/lib64/libutils.so"] == b"vndk"
    assert {"android/vendor/lib64/libagm.so", "android/vendor/lib64/libats.so", "android/system/lib64/libc.so", "android/system/bin/tinymix",
            "android/system/bin/linker64", "android/vendor/etc/acdbdata/card/a.acdb", "android/vendor/etc/usecaseKvManager.xml",
            "android/vendor/lib/rfsa/adsp/xra_resources/one.bin", "firmware/adsp.mdt", "firmware/battmgr.jsn"} <= set(got)
    assert not [n for n in got if "unrelated" in n or "mbn" in n or "syncboss" in n or "cdsp" in n or "other.xml" in n], sorted(got)
    assert any("libmissing.so" in line for line in said)
    return extras.archive(got)


def test_extras_link():
    data = test_extras_collection()
    real = q3s_serve.find
    with tempfile.TemporaryDirectory() as room:
        home = Path(room, "q3s")
        home.mkdir()
        (home / "q3stone").write_bytes(b"player")
        packed = Path(room, "extras.tar")
        receiver = program_file("q3extras")
        receiver["HOME"], receiver["READY"] = str(home), f"{room}/run/ready"
        small = extras.archive({"android/new": b"n", "android/vendor/bin/x": b"", "firmware/adsp.mdt": b"2"})
        try:
            for content, answer in ((data, "arrived"), (data, "already"), (small, "arrived"), (extras.archive({"elsewhere/x": b"1"}), None)):
                packed.write_bytes(content)
                near, far = socket.socketpair()
                q3s_serve.find = lambda port: near
                sender = threading.Thread(target=q3s_serve.send_extras, args=(str(packed),))
                sender.start()
                with far:
                    if answer:
                        assert answer in receiver["serve"](far)
                        receiver["ready"]()
                    else:
                        try:
                            receiver["serve"](far)
                        except ValueError:
                            pass
                        else:
                            raise AssertionError("an unexpected file was accepted")
                sender.join(10)
                assert not sender.is_alive()
        finally:
            q3s_serve.find = real
        assert (home / "android/new").read_bytes() == b"n" and not (home / "android/vendor/lib64").exists()
        assert (home / "firmware/adsp.mdt").read_bytes() == b"2" and not (home / "extras.tar").exists()
        assert (home / "android/vendor/bin/q3stone").stat().st_mode & 0o111 and Path(room, "run/ready").exists()


def turned(axis, degrees, v):
    x, y, z = axis
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    k = x * v[0] + y * v[1] + z * v[2]
    cross = (y * v[2] - z * v[1], z * v[0] - x * v[2], x * v[1] - y * v[0])
    return [v[i] * c + cross[i] * s + axis[i] * k * (1 - c) for i in range(3)]


def test_head_calibration():
    cal = program_file("q3headcal")
    right, up, forward = (1, 0, 0), (0, 1, 0), (0, 0, -1)
    tilted = lambda v: turned((0.6, 0.0, 0.8), 40, v)
    for place in (lambda v: list(v), tilted, lambda v: [v[2], -v[0], -v[1]]):
        for nod in (30, 50, 70):
            seen_down = place(turned(right, nod, up))
            got_up, got_forward = cal["mounting"](place(up), seen_down)
            assert cal["angle"](got_up, place(up)) < 0.1 and cal["angle"](got_forward, place(forward)) < 0.1, (nod, got_up, got_forward)
    assert cal["snapped"](cal["unit"]([0.99, 0.08, 0.0]), cal["unit"]([0.05, 0.1, 1.0])) == ([1.0, 0.0, 0.0], [0.0, 0.0, 1.0])
    slanted = tilted(up), tilted(forward)
    assert cal["snapped"](*slanted) == slanted


def test_syncboss_fifo():
    tracker = installed("q3sheadtrack")
    parser = tracker[tracker.index("def syncboss_records("):tracker.index("def samples(")]
    scope = {"QUEST3": True, "struct": struct}
    exec(parser, scope)
    decode = scope["syncboss_records"]
    sample = scope["imu_sample"]
    eureka = struct.pack("<Q7h", 1059872, 98, -4036, -500, -563, -51, -33, 864)
    ts, accel, gyro = sample(eureka)
    assert ts == 1059872 and accel == (98 / 4096, -4036 / 4096, -500 / 4096)
    assert gyro == (-563 / 16.384, -51 / 16.384, -33 / 16.384)
    assert sample(eureka[:-1]) is None
    scope["QUEST3"] = False
    assert sample(eureka) is None
    assert sample(struct.pack("<Q7f", 123, 0, 1, 0, -2, 3, 4, 20)) == (123, (0, 1, 0), (-2, 3, 4))
    imu = struct.pack("<Q7f", 123456, 0, 1, 0, 0, 0, 0, 0)
    for version, length in ((2, 12), (3, 21)):
        header = bytes((version, length, 0)) + bytes(length - 3)
        driver = bytes((version, length, 1)) + bytes(length - 3)
        packet = header + bytes((0x50, 0, len(imu))) + imu
        status = header + bytes((0x55, 0, 1, 0))
        assert list(decode(packet + driver + bytes(8) + status + packet)) == [
            (0x50, imu), (0x55, b"\0"), (0x50, imu)
        ]
        for bad in (b"\x01\x0c\0", packet[:-1], driver + bytes(7)):
            try:
                list(decode(bad))
            except ValueError:
                continue
            raise AssertionError("accepted a malformed SyncBoss record")


def test_head_tracking():
    tracker, warp = installed("q3sheadtrack"), installed("q3sgpuwarp")
    head = {"time": time, "mmap": mmap, "struct": struct, "math": math, "log": lambda text: None}
    exec(warp[warp.index("class Head:"):warp.index("LENSES = [63.0]")], head)
    with tempfile.TemporaryDirectory() as room:
        for old, new in (("/dev/shm/", room + "/"), ("/run/", room + "/"), ("/var/lib/q3s/", room + "/"), ("/opt/q3s/", room + "/"), ("/dev/kmsg", room + "/kmsg")):
            tracker = tracker.replace(old, new)
        Path(room, "quest3").write_text("")
        Path(room, "tracker").write_text(tracker)
        pose = head["Head"](room + "/q2pose")
        looks = {}
        for mounted in (False, True):
            if mounted:
                Path(room, "imu-mount").write_text("1 0 0 0 0 1\n")
            process = subprocess.Popen([sys.executable, room + "/tracker"], env={**os.environ, "Q2HT_FAKE": "1"}, stdout=subprocess.DEVNULL)
            pose.map, pose.tried, ways = None, 0, []
            while process.poll() is None:
                time.sleep(0.02)
                matrix = pose.read()
                if matrix:
                    ways.append([-matrix[6], -matrix[7], -matrix[8]])
            assert process.returncode == 0, Path(room, "kmsg").read_text()
            looks[mounted] = ways
        assert not looks[False] and len(looks[True]) > 100
        first, last = looks[True][5], looks[True][-1]
        assert first[2] < -0.99 and abs(first[1]) < 0.05, first
        assert last[0] < -0.98 and abs(last[1]) < 0.05, last
        assert pose.read(time.time() + 5) is None
        raw = bytearray(4096)
        struct.pack_into("<I8d", raw, 0, 2, *([0.0] * 8))
        struct.pack_into("<8d", raw, 8, 1.0, 0.0, 0.0, 0.0, time.monotonic(), 0.0, 0.0, 0.0)
        raw[96:100] = b"META"
        struct.pack_into("<d", raw, 104, time.monotonic())
        Path(room, "meta").write_bytes(raw)
        meta = head["Head"](room + "/meta")
        meta.moved()
        assert meta.live and meta.now[0] > 0.999
        time.sleep(0.4)
        meta.moved()
        assert meta.live and meta.now[0] > 0.999
        meta.seen -= 3
        meta.moved()
        assert not meta.live and meta.now == head["Head"].STILL


class FakeQuest(FakeHeadset):
    def index(self, roots):
        return {p: d if isinstance(d, str) else None for p, d in self.all.items() if any(p == r or p.startswith(r + "/") for r in roots)}

    def shell(self, command):
        if command.startswith("ls /vendor/firmware"):
            return "\n".join(p.rsplit("/", 1)[1] for p in self.all if p.startswith("/vendor/firmware/"))
        return "/apex/com.android.vndk.v34\n" if "vndk" in command else ""

    def sizes(self, paths):
        return {p: 1 for p in paths if p in self.all}

    def read(self, paths):
        return {p: self.all[p] for p in paths if isinstance(self.all.get(p), bytes)}


def test_tracking_collection():
    bionic = "/apex/com.android.runtime/lib64/bionic/libc.so"
    files = {bionic: elf(), "/system/lib64/libc.so": bionic, "/odm/bin/trackingservice": elf("libc.so", "libossdk.oculus.so"),
             "/odm/lib64/libtrackingengines.so": elf("libc.so"), "/odm/lib64/libossdk.oculus.so": elf(), "/odm/lib64/libripcmanager.oculus.so": elf(),
             "/system_ext/lib64/libripcclient.oculus.so": elf(extra=tracking.RIPC_WAIT), "/vendor/lib64/com.qti.settings.eureka.so": elf(),
             "/odm/bin/hw/vendor.oculus.hardware.sensors@1.0-service": elf("libsyncboss.so"), "/odm/lib64/libsyncboss.so": elf("libQSEEComAPI.so"),
             "/vendor/lib64/libQSEEComAPI.so": elf(), "/odm/bin/hw/hotplugd": elf(), "/odm/etc/camera/tuning.bin": b"t", "/odm/etc/camera/syncboss.bin": b"never",
             "/odm/etc/vintf/manifest.xml": b"<manifest><hal><name>vendor.oculus.hardware.sensors</name></hal><hal><name>vendor.oculus.fwupdate</name></hal></manifest>",
             "/vendor/firmware/cdsp.mdt": b"c", "/vendor/firmware/evass.mbn": b"e", "/vendor/firmware/attestation64.mbn": b"never", "/vendor/firmware/syncboss.bin": b"never",
             "/persist/calibration/camera_calibration.json": b"{}", "/persist/data/key": b"never", "/system/etc/iot": "/odm/etc/iot", "/odm/etc/iot/m.bin": b"m"}
    got, report = tracking.collect(FakeQuest(files), lambda line: None)
    assert got["meta/system/lib64/libc.so"] == bionic and got["meta" + bionic] == files[bionic]
    assert {"meta/odm/bin/trackingservice", "meta/odm/lib64/libsyncboss.so", "meta/vendor/lib64/com.qti.settings.eureka.so", "meta/odm/etc/camera/tuning.bin",
            "meta/odm/etc/iot/m.bin", "firmware/cdsp.mdt", "firmware/evass.mbn", "persist/calibration/camera_calibration.json", "meta/q2/paths"} <= set(got)
    assert got["meta/system_ext/lib64/libripcclient.oculus.so"].endswith(tracking.RIPC_SHORT)
    assert b"sensors" in got["meta/odm/etc/vintf/manifest.xml"] and b"fwupdate" not in got["meta/odm/etc/vintf/manifest.xml"]
    assert not [n for n, d in got.items() if d == b"never" or "hotplug" in n or "QSEE" in n], sorted(got)
    assert any("libQSEEComAPI" in line for line in report)
    return got


def test_tracking_link():
    got = test_tracking_collection()
    with tempfile.TemporaryDirectory() as room:
        packed = Path(room, "tracking.tar")
        with open(packed, "wb") as f:
            tracking.archive(got, f)
        home = Path(room, "q3s")
        home.mkdir()
        receiver = program_file("q3extras")
        receiver.update(HOME=str(home), READY=f"{room}/run/ready", KIND="meta")
        blob = packed.read_bytes()
        for answer in ("arrived", "already"):
            near, far = socket.socketpair()
            head = hashlib.sha256(blob).digest() + struct.pack(">Q", len(blob))
            sender = threading.Thread(target=lambda: (near.sendall(head), near.recv(1) == b"S" and (near.sendall(blob), near.recv(1))))
            sender.start()
            with far, near:
                assert answer in receiver["serve"](far)
                sender.join(10)
            receiver["ready"]()
        assert os.readlink(home / "meta/system/lib64/libc.so") == "/apex/com.android.runtime/lib64/bionic/libc.so"
        assert (home / "firmware/cdsp.mdt").read_bytes() == b"c" and (home / "persist/calibration/camera_calibration.json").exists()
        assert (home / "meta/odm/bin/trackingservice").stat().st_mode & 0o111 and not (home / "android").exists()


def test_vr_files():
    files = steamos_files()
    driver, layer = files["usr/share/q3svr/driver_q2hmd.so"][0], files["usr/share/q3svr/libq2vrdisplay.so"][0]
    assert b"Q2VR_Q3_TILT" in driver and b"Q2VR_Q3_IPD" in driver and b"Quest 3 SteamOS\0" in driver and b"4128x2208" in layer
    init = files["init.q3s"][0].decode()
    assert "Q2VR_QUEST3=1" in init and "SteamVR is not ported" not in files["etc/q3s"][0].decode()
    assert {f"etc/q3tracker/{n}" for n in ("island-inner.sh", "q2metapose", "q2logd.py", "q2ctlinput.py", "q2/libq2island.so", "q2/q2islandhost", "q2/q2haptics")} <= set(files)
    guard = files["etc/q3tracker/q2/libq2island.so"][0]
    for name in ("syncboss packet", "syncboss_input_update_firmware", "syncboss_reset_to_spl", "syncboss_fpga_erase_flash", "syncboss_write_provisioning_data"):
        assert name.encode() in guard, name
    for name in ("etc/q3tracking", "etc/q3tracker/island-inner.sh"):
        subprocess.run(["bash", "-n"], input=files[name][0], check=True)
    for name in ("syncboss_spi.ko", "meta_swd.ko"):
        assert b"refused (Quest 3" in files[f"lib/modules/{name}"][0], name


def test_vr_start():
    init = steamos_files()["init.q3s"][0].decode()
    begin = init.index("if [ -e /opt/q3s/quest3 ]; then   # Quest 3: two panels")
    part = init[init.index("\n", begin) + 1:init.index('elif [ "$LVL" -lt 5 ]', begin)]
    with tempfile.TemporaryDirectory() as room:
        Path(room, "scale").touch()
        script = part.replace("/run/q3skms.scale", f"{room}/scale").replace("/var/lib/q3s/", f"{room}/").replace("/proc/cmdline", f"{room}/cmdline")

        def start(percent, command, lens=None):
            Path(room, "cmdline").write_text(command)
            if lens:
                Path(room, "quest3-lens").write_text(lens)
            text = subprocess.run(["bash", "-c", f'L() {{ :; }}; LVL=0; PSCALE={percent}\n{script}\necho "$DISPENV"'], capture_output=True, text=True, check=True).stdout
            return dict(w.split("=", 1) for w in text.split() if "=" in w)

        usual = start(80, "a quest3_shift=144 quest3_tilt=21.0")
        assert (usual["Q2VR_DISPLAY_W"], usual["Q2VR_DISPLAY_H"], usual["Q2VR_Q3_SHIFT"], usual["Q2VR_Q3_TILT"], usual["Q2VR_Q3_FOCALPX"]) == ("3296", "1764", "144", "21000", "1448"), usual
        other = start(100, "quest3_shift=10 quest3_tilt=1", "tilt=20.5\ninward=0.003\nfocal = 0.03\n")
        assert (other["Q2VR_DISPLAY_W"], other["Q2VR_Q3_SHIFT"], other["Q2VR_Q3_TILT"], other["Q2VR_Q3_FOCALPX"]) == ("4128", "144", "20500", "1438"), other


def test_pointer():
    space = {"__name__": "remote"}
    exec(compile(steamos_files()["etc/q3s-remote"][0], "remote", "exec"), space)
    with tempfile.TemporaryDirectory() as room:
        pointer = space["Pointer"](f"{room}/p", f"{room}/active")
        state = lambda: struct.unpack_from("<5d", Path(room, "p").read_bytes(), 8)
        assert not pointer.take("m", ["1", "1"], 100, 100) and not pointer.take("b", ["1", "1"], 100, 100)
        Path(room, "active").touch()
        assert pointer.take("m", ["0", "0"], 100, 100) and state()[0] > 0 and state()[1] > 0
        assert pointer.take("b", ["1", "1"], 100, 100) and state()[2] == 1
        Path(room, "active").unlink()
        assert pointer.take("b", ["1", "0"], 100, 100) and state()[2] == 0
        assert not pointer.take("k", ["Return", "1"], 100, 100)


def engine(cold):
    words = [tracking.NOP] * 400
    words[10:12] = 0xD63F0100, 0x36000000 | 40 << 5
    refer = 200 if cold else 60
    if cold:
        words[60] = 0x94000000 | 190 - 60
        words[190] = 0xD10583FF
    message = 0x3010
    words[refer] = 0x90000000 | (message >> 12) - (4 * refer >> 12) >> 2 << 5 | ((message >> 12) - (4 * refer >> 12) & 3) << 29 | 1
    words[refer + 1] = 0x91000000 | (message & 0xFFF) << 10 | 1 << 5 | 1
    head = b"\x7fELF\x02" + bytes(27) + struct.pack("<Q", 64) + bytes(14) + struct.pack("<HH", 56, 1)
    head = head.ljust(64, b"\0") + struct.pack("<IIQQQQQQ", 1, 5, 0x1000, 0, 0, 0x4000, 0x4000, 4096)
    code = b"".join(w.to_bytes(4, "little") for w in words)
    return head.ljust(0x1000, b"\0") + code.ljust(message, b"\0") + tracking.PRIORITY + bytes(0x1000)


def test_engine_priority_check():
    for cold in (False, True):
        assert tracking.priority_check(engine(cold)) == (0x1000 + 44, tracking.NOP), cold
    assert tracking.priority_check(engine(False).replace(tracking.PRIORITY, b"x" * len(tracking.PRIORITY))) is None


def test_lens_sensor():
    inner = steamos_files()["etc/q3tracker/island-inner.sh"][0].decode()
    begin = inner.index("  N=; for f in /sys/bus/i2c")
    part = inner[begin:inner.index('chmod 666 $R/q2/props', begin)].replace("/sys/bus", "$T/bus").rsplit("fi\n", 1)[0]
    with tempfile.TemporaryDirectory() as room:
        for name, text in (("r/q2/props", ""), ("p/IPD_MIN_ADC", "5000.50"), ("p/IPD_MAX_ADC", "-7000.50")):
            Path(room, name).parent.mkdir(parents=True, exist_ok=True)
            Path(room, name).write_text(text)
        run = lambda: subprocess.run(["bash", "-c", "log() { :; }\n" + part], env={**os.environ, "T": room, "R": room + "/r", "P": room + "/p"}, check=True)
        run()
        assert "sysfs_nodes=/q2/lenses\n" in Path(room, "r/q2/props").read_text() and Path(room, "r/q2/lenses").read_text() == "-1000\n"
        node = Path(room, "bus/i2c/drivers/ak09973/0-0010/iio:device1/in_magn_z_raw")
        node.parent.mkdir(parents=True)
        node.write_text("1200\n")
        run()
        assert Path(room, "r/q2/props").read_text().splitlines()[-2] == f"ro.iad.sysfs_nodes={node}"


def program(name):
    module = types.ModuleType(name)
    exec(compile((PROJECT / "port" / name).read_text(), name, "exec"), module.__dict__)
    return module


def pose(run, head, hand=None, frame=(1.0, 0.0, 0.0, 0.0, 0.0), now=None):
    now = now or time.monotonic()
    data = bytearray(512)
    struct.pack_into("<I", data, 0, 2)
    struct.pack_into("<4d", data, 8, 1, 0, 0, 0)
    struct.pack_into("<3d", data, 72, *head)
    data[96:100] = b"META"
    struct.pack_into("<Id", data, 100, run, now)
    data[192:196] = b"FRAM"
    struct.pack_into("<5d", data, 200, *frame)
    if hand:
        data[384:388] = b"MCTL"
        struct.pack_into("<d", data, 392, now)
        struct.pack_into("<3d", data, 384 + 48, *hand)
    return bytes(data)


def buttons(grip=0.0, sticks=0):
    data = bytearray(264)
    for hand in (0, 1):
        struct.pack_into("<16d", data, 8 + 128 * hand, 1, 1, 0, 0, 0, 0, 0, 0, 0, grip if hand else 0, 0, 0, 4 if sticks > hand else 0, 0, 90, 0)
    return bytes(data)


def test_boundary():
    q3room = program("q3room")
    said, files, buzzes = [], {}, []
    told = []
    room = q3room.Room(said.append, lambda seconds, hand=1: buzzes.append(seconds), files.__setitem__, lambda text, seconds: told.append(text))
    now = time.monotonic()
    step = [now]

    def see(run, head, hand=None, frame=(1.0, 0.0, 0.0, 0.0, 0.0), grip=0.0, size=2.0):
        step[0] += 0.02
        room.look(q3room.Look(pose(run, head, hand, frame, step[0]), buttons(grip), step[0]), step[0], size)

    corners = lambda: [int(v) for v in files[q3room.AREA].split()]
    see(5, (0.5, 1.6, -0.25))
    assert corners() == [2000, 2000, -500, -1250, -500, 750, 1500, 750, 1500, -1250]
    turn = math.sqrt(0.5), math.sqrt(0.5)
    see(6, (0, 1.6, 0), frame=(*turn, 0.25, 0.0, 0.5))
    c, s = 0.0, 1.0
    want = []
    for x, z in ((-0.5, -1.25), (-0.5, 0.75), (1.5, 0.75), (1.5, -1.25)):
        want += [c * x + s * z + 0.25, c * z - s * x + 0.5]
    assert all(abs(a - b * 1000) <= 1 for a, b in zip(corners()[2:], want)), corners()

    room.begin(step[0])
    see(7, (0, 1.6, 0), (0.2, 0.33, 0.1))
    see(8, (0, 1.6, 0), (0.2, 0.33, 0.1), grip=1.0)
    assert float(files[q3room.FLOOR]) == 0.3 and room.step == "edge"
    path = [(-1.5 + i / 20, -1.0) for i in range(60)] + [(1.5, -1.0 + i / 20) for i in range(40)] + [(1.5 - i / 20, 1.0) for i in range(60)] + [(-1.5, 1.0 - i / 20) for i in range(40)]
    see(9, (0, 1.6, 0), (path[0][0], 1.0, path[0][1]))
    for n, (x, z) in enumerate(path):
        see(10 + n, (0, 1.6, 0), (x, 1.0, z), grip=1.0)
    see(900, (0, 1.6, 0), (path[-1][0], 1.0, path[-1][1]))
    drawn = corners()
    ring = [(drawn[i] / 1000, drawn[i + 1] / 1000) for i in range(2, len(drawn), 2)]
    assert room.step is None and 4 <= len(ring) <= 24 and abs(q3room.area(ring) - 6.0) < 0.25, ring
    assert 2400 <= drawn[0] <= 3000 and 1600 <= drawn[1] <= 2000, drawn[:2]
    assert len(buzzes) > 10 and "step 1" in told[0] and "step 2" in told[1] and "6.0" in told[-1], told

    room.begin(step[0])
    see(901, (0, 1.6, 0), (0, 0.03, 0))
    see(902, (0, 1.6, 0), (0, 0.03, 0), grip=1.0)
    see(903, (0, 1.6, 0), (0, 1, 0))
    for x in range(6):
        see(904 + x, (0, 1.6, 0), (x / 10, 1, 0), grip=1.0)
    see(950, (0, 1.6, 0), (0.5, 1, 0))
    assert room.step == "edge" and "draw it again" in said[-1] and corners() == drawn
    step[0] += 200
    see(951, (0, 1.6, 0), (0, 1, 0))
    assert room.step is None and "the old one stays" in said[-1] and corners() == drawn
    see(3, (0, 1.6, 0))
    assert corners()[:2] == [2000, 2000] and any("once more" in t for t in said)
    see(2, (0, 1.6, 0), size=0.0)
    assert room.ring is None

    pressed = lambda n, t: room.toggle(q3room.Look(None, buttons(sticks=n), t), t)
    assert not pressed(2, 10.0) and not pressed(2, 10.5) and pressed(2, 10.9) == "eyes" and not pressed(2, 12.0) and pressed(2, 13.1) == "draw" and not pressed(2, 20.0)
    assert not pressed(0, 20.1) and not pressed(1, 20.2) and not pressed(1, 24.0) and not pressed(2, 24.1) and pressed(2, 25.0) == "eyes"


def test_tuning():
    q3room = program("q3room")
    told, files = [], {}
    tuner = q3room.Tuner(lambda text, seconds: told.append(text), files.__setitem__, 4)

    def look(tilt, pressed=0):
        data = bytearray(buttons())
        struct.pack_into("<2d", data, 8 + 128 + 88, tilt, pressed)
        return q3room.Look(None, bytes(data), 0.0)

    tuner.begin(0.0)
    tuner.step(look(0.9), 0.5)
    assert tuner.value == 4
    for t in (1.1, 1.2, 1.5):
        tuner.step(look(0.9), t)
    assert tuner.value == 8 and files[q3room.AHEAD] == "8\n" and "+8 ms" in told[-1]
    tuner.step(look(0.0), 1.6)
    tuner.step(look(-1.0), 1.7)
    assert tuner.value == 6
    for t in range(100):
        tuner.step(look(1.0), 2.0 + t)
    assert tuner.value == 30 and tuner.on
    tuner.step(look(0, 1), 200.0)
    assert not tuner.on and "Saved" in told[-1]


def test_notice():
    q3view = program("q3view")
    with tempfile.TemporaryDirectory() as room:
        notice = q3view.Notice(None, f"{room}/notice")
        assert notice.wanted() == ""
        q3room = program("q3room")
        q3room.NOTICE = f"{room}/notice"
        q3room.notice("One\nTwo", 5)
        assert notice.wanted() == "One\nTwo\n"
        q3room.notice("One", -1)
        assert notice.wanted() == ""
    try:
        paper = q3view.Paper()
    except OSError:
        return
    data = ctypes.string_at(paper.write("Boundary, step 1 of 2\nPut the right controller on the floor"), q3view.PAPER[0] * q3view.PAPER[1] * 4)
    assert len(set(data[2::4])) > 20 and set(data[3::4]) == {255}


def camera_calibration():
    tilt = math.radians(-11)
    c, s = math.cos(tilt), math.sin(tilt)
    cameras = []
    for number, x in (("4", -0.03), ("5", 0.03)):
        cameras.append({"Id": number, "ImageSize": [2328, 1748], "Projection": {"Coefficients": [1050.0, 1160.0, 875.0]},
                        "Distortion": {"Model": "Fisheye62", "Coefficients": [-0.25, 0.45, -0.9, 0.95, -0.5, 0.11, 0.0, 0.0]},
                        "DeviceFromCamera": [1, 0, 0, x, 0, -c, s, -0.02, 0, -s, -c, -0.06, 0, 0, 0, 1]})
    return {"CameraCalibration": cameras}


def test_camera_view():
    q3eyesmap, q3view, q3look = program("q3eyesmap"), program("q3view"), program("q3look")
    calibration = camera_calibration()
    data = q3eyesmap.build(calibration)
    magic, w, h, gw, gh, sw, sh, left, right = struct.unpack_from("<9I", data)
    assert (w % 16, h % 16, gw, gh, sw, sh, left, right) == (0, 0, w // 16 + 1, h // 16 + 1, 2328, 1748, 4, 5) and len(data) == 36 + gw * gh * 16
    assert magic == q3view.MAGIC == q3look.MAGIC == int(re.search(r"#define MAGIC (\w+)", (PROJECT / "src/android/q3eyes.c").read_text())[1], 16)
    assert abs(q3view.WIDTH - (q3eyesmap.RIGHT - q3eyesmap.LEFT)) < 1e-9 and abs(q3view.CENTRE[1] - (q3eyesmap.TOP - h * q3eyesmap.SCALE / 2)) < 1e-6
    assert q3view.CENTRE[2] == -q3eyesmap.DISTANCE and q3eyesmap.LEFT == -q3eyesmap.RIGHT
    for camera, x in zip(calibration["CameraCalibration"], (-0.03, 0.03)):
        ahead = q3eyesmap.project(camera, (x, -0.02 - 5 * math.tan(math.radians(11)), -0.06 - 5))
        assert math.dist(ahead, (1160, 875)) < 0.01, ahead
        up, aside = q3eyesmap.project(camera, (x, 1, -3)), q3eyesmap.project(camera, (x + 1, 0, -3))
        assert up[1] < ahead[1] - 100 and aside[0] > ahead[0] + 100
    m = q3view.placed((1, 0, 0, 0), (1, 2, 3))
    assert [round(v, 3) for v in m] == [1, 0, 0, 1, 0, 1, 0, round(2 + q3view.CENTRE[1], 3), 0, 0, 1, 1.5]
    m = q3view.placed((math.sqrt(0.5), 0, math.sqrt(0.5), 0), (0, 0, 0))
    assert abs(m[3] + 1.5) < 1e-6 and abs(m[11]) < 1e-6

    with tempfile.TemporaryDirectory() as room:
        path = f"{room}/eyes"
        w, h, now = 64, 32, time.monotonic()
        head = bytearray(4096)
        struct.pack_into("<6I", head, 0, q3view.MAGIC, w, h, 3, 1, 7)
        struct.pack_into("<3d", head, 32, 0, now, 0)
        Path(path).write_bytes(head + bytes(w * h * 4) + bytes(range(256)) * (w * h * 4 // 256) + bytes(w * h * 4))
        pictures = q3view.Pictures(path)
        assert pictures.next() == (w, h, 4096 + w * h * 4, now) and pictures.next() is None
        found = q3look.newest(path)
        assert found[:3] == (w, h, 7) and found[4][:256] == bytes(range(256)) and q3look.judge(w, h, found[4])[0] > 50
        Path(f"{room}/pose").write_bytes(pose(3, (0.1, 1.5, 0.2), now=now).ljust(4096, b"\0"))
        poses = q3view.Poses(f"{room}/pose")
        poses.note()
        assert poses.at(now) == ((1, 0, 0, 0), (0.1, 1.5, 0.2))
        poses.map.close()
        pictures.close()
    source = (PROJECT / "src/android/q3eyes.c").read_text()
    assert "struct head { uint32_t magic, w, h, slots; volatile uint32_t newest, count; volatile int32_t pid; uint32_t pad; volatile double time[SLOTS]; }" in source


def test_loudness():
    if not shutil.which("clang"):
        return
    source = """
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include "loud.h"
int main(int argc, char **argv) {
	static struct loud l; static short b[1920];
	double level = atof(argv[1]), hz = atof(argv[2]), at = 0, sum = 0, top = 0;
	for (int k = 0; k < 2000; k++) {
		for (int i = 0; i < 960; i++, at += hz / 48000) { double v = sin(2 * M_PI * at); if (argc > 3) v = v > 0 ? 1 : -1; b[2 * i] = b[2 * i + 1] = level * v * 32767; }
		loud(&l, b, 960);
		for (int i = 0; i < 1920; i++) { double v = b[i] / 32767.0; if (fabs(v) > top) top = fabs(v); if (k >= 1750) sum += v * v; }
	}
	printf("%f %f", top, sqrt(sum / (250 * 1920)));
}
"""
    with tempfile.TemporaryDirectory() as room:
        Path(room, "t.c").write_text(source)
        subprocess.run(["clang", "-O2", "-I", str(PROJECT / "src/android"), "-o", f"{room}/t", f"{room}/t.c", "-lm"], check=True)
        run = lambda *a: [float(v) for v in subprocess.run([f"{room}/t", *map(str, a)], capture_output=True, text=True, check=True).stdout.split()]
        for loudest in ((1, 1000), (1, 400, "square"), (1, 50)):
            top, average = run(*loudest)
            assert top <= 0.2501 and average <= 0.102, (loudest, top, average)
        quiet = run(0.02, 1000)
        assert 0.008 < quiet[1] < 0.0125, quiet


def test_sound_output():
    script = steamos_files()["etc/q3s-sound"][0].decode()
    part = script[script.index("plugged() {"):script.index("while :; do ( in_android")]
    with tempfile.TemporaryDirectory() as room:
        Path(room, "bin").mkdir()
        for name, text in (("amixer", f"#!/bin/sh\ngrep -q on {room}/jack && echo '  : values=on' || echo '  : values=off'\n"), ("tee", "#!/bin/sh\ncat > $1\n"), ("pkill", f"#!/bin/sh\ntouch {room}/changed\n")):
            Path(room, "bin", name).write_text(text)
            Path(room, "bin", name).chmod(0o755)
        Path(room, "jack").write_text("off")
        os.mkfifo(f"{room}/pipe")
        part = part.replace("/opt/q3s/quest3", room).replace("/var/log/q3s/sound.log", f"{room}/sound.log").replace("sleep 1", "sleep 0.1").replace("sleep 3", "sleep 0.1")
        player = f"""
L() {{ echo "$*" >> {room}/said; }}
P={room}/pipe
in_android() {{
	echo "$2" >> {room}/played
	[ "$2" = speakers ] || {{ echo "agm_session_open: -22"; return 1; }}
	rm -f {room}/changed; n=0
	while [ ! -e {room}/changed ] && [ $n -lt 100 ]; do sleep 0.05; n=$((n+1)); done
	echo "0 of 0 buffers refused"
}}
"""
        run = subprocess.Popen(["sh", "-c", player + part], env={**os.environ, "PATH": f"{room}/bin:{os.environ['PATH']}"}, start_new_session=True)
        keep = os.open(f"{room}/pipe", os.O_RDWR)
        try:
            time.sleep(0.6)
            Path(room, "jack").write_text("on")
            time.sleep(1.5)
            Path(room, "jack").write_text("off")
            time.sleep(1.0)
        finally:
            os.killpg(run.pid, 9)
            run.wait()
            os.close(keep)
        played, said = Path(room, "played").read_text().split(), Path(room, "said").read_text()
        assert played[:3] == ["speakers", "headphones", "speakers"] and said.count("sound goes to the speakers") == 2 and "sound goes to the headphones" in said, (played, said)
        assert "do not work yet" in said


def test_tracking_caretaker():
    script = (PROJECT / "port" / "q3tracking").read_text()
    with tempfile.TemporaryDirectory() as room:
        for folder in ("bin", "logs/island-1", "run", "home/meta", "lib"):
            Path(room, folder).mkdir(parents=True)
        Path(room, "logs/island-1/run.txt").write_text("12:00 tracking ENDED\n")
        Path(room, "lib/metatracking").touch()
        Path(room, "home/meta/island-inner.sh").write_text(f"echo start >> {room}/calls; echo 't+5s: newest state at 1, new states/5s 3950 (x' > {room}/logs/metapose.txt; echo 2 > {room}/alive\n")
        Path(room, "bin/systemctl").write_text(f"""#!/bin/bash
case "$*" in
	"is-active -q q3s-meta") n=$(cat {room}/alive); echo $((n-1)) > {room}/alive; [ $n -gt 0 ] ;;
	*) echo "$*" >> {room}/calls ;;
esac
""")
        Path(room, "bin/systemctl").chmod(0o755)
        text = script.replace("/var/lib/q3s", f"{room}/lib").replace("/var/log/q3s", f"{room}/logs").replace("/run/q3s", f"{room}/run").replace("H=/opt/q3s", f"H={room}/home").replace("/dev/kmsg", "/dev/null")
        text = text.replace("{1..40}", "{1..1}").replace("sleep 1;", ":;").replace("sleep 2;", ":;").replace("sleep 3", ":").replace("case ${1:-} in", "drivers() { :; }\ncase ${1:-} in")
        Path(room, "tracking").write_text(text)
        out = subprocess.run(["bash", f"{room}/tracking", "live"], env={**os.environ, "PATH": f"{room}/bin:{os.environ['PATH']}"}, capture_output=True, text=True, timeout=30)
        calls = Path(room, "calls").read_text().splitlines()
        assert calls.count("start") == 4 and calls.count("stop q3s-motion") == 4 and calls[-1] == "start q3s-motion" and "rotation only now" in out.stdout, (calls, out)
        assert "position tracking works after" in out.stdout and "tracking ENDED" in out.stdout
        Path(room, "lib/metatracking").unlink()
        assert "Test position tracking" in subprocess.run(["bash", f"{room}/tracking", "live"], capture_output=True, text=True, timeout=30).stdout


def test_camera_drivers():
    script = (PROJECT / "port" / "q3tracking").read_text()
    part = script[script.index("alone() {"):script.index("files() {")]
    drivers = re.search(r'DRIVERS="([^"]+)"', script)[1].split()
    with tempfile.TemporaryDirectory() as room:
        Path(room, "bin").mkdir()
        Path(room, "modules").mkdir()
        for m in drivers:
            Path(room, "modules", f"{m}.ko").touch()
        for name in ("insmod", "udevadm"):
            Path(room, "bin", name).write_text(f'#!/bin/sh\necho {name} "$*" >> {room}/calls\n[ ! -e {room}/broken ] || [ {name} != insmod ]\n')
            Path(room, "bin", name).chmod(0o755)
        shell = f'H={room}; RULES={room}/rules; DRIVERS="{" ".join(drivers)}"; say() {{ echo "$*"; }}\n' + part.replace("/proc/modules", "/dev/null").replace("[ -e $m ] || missing", "true || missing").replace("sleep 0.5", ":") + "\ndrivers; echo result $?"
        run = lambda: subprocess.run(["bash", "-c", shell], env={**os.environ, "PATH": f"{room}/bin:{os.environ['PATH']}"}, capture_output=True, text=True, timeout=30).stdout
        assert "result 0" in run()
        calls = Path(room, "calls").read_text().splitlines()
        at = next(i for i, c in enumerate(calls) if c.endswith("/camera.ko"))
        assert calls[0] == "udevadm control --reload" and calls[at - 1].endswith("--stop-exec-queue") and calls[at + 1].endswith("--start-exec-queue") and len(calls) == len(drivers) + 3, calls
        assert Path(room, "rules/60-persistent-v4l.rules").read_text() == "" and 'MODE="0600"' in Path(room, "rules/99-q3s-cameras.rules").read_text()
        Path(room, "calls").unlink()
        Path(room, "broken").touch()
        assert "did not load" in run() and "result 1" in run()


def test_late_aiming():
    q3room = program("q3room")
    with tempfile.TemporaryDirectory() as room:
        q3room.LATE, q3room.STATE = f"{room}/tw", f"{room}/state"
        said = []
        q3room.say = said.append
        q3room.late()
        assert Path(room, "tw").read_text().strip() == "0"
        q3room.late()
        assert not Path(room, "tw").exists() and len(said) == 2
        Path(room, "aim").write_text("900 pictures\n")
        assert q3room.aimed("", f"{room}/aim") == "900 pictures" and len(said) == 3
        assert q3room.aimed("900 pictures", f"{room}/aim") == "900 pictures" and len(said) == 3
        assert q3room.aimed("x", f"{room}/none") == "x"
    script = next(d for d, _ in steamos_files().values() if b"export Q2VR_TW=" in d or b"export Q3SVR_TW=" in d).decode()
    line = re.search(r"export \w+_TW=(\$\(.*?\))   #", script)[1]
    with tempfile.TemporaryDirectory() as room:
        value = lambda: subprocess.run(["bash", "-c", "echo " + line.replace("/var/lib/q3s", room).replace("/opt/q3s", room)], capture_output=True, text=True).stdout.strip()
        assert value() == "0"
        Path(room, "quest3").touch()
        assert value() == "1"
        Path(room, "tw").write_text("0\n")
        assert value() == "0"


def test_picture_check():
    q3view = program("q3view")
    sys.modules["q3look"] = q3look = program("q3look")
    q3check = program("q3check")
    board = q3view.dots()
    assert len(board) == 1024 * 1024 * 4
    at = lambda x, y: board[(y * 1024 + x) * 4:(y * 1024 + x) * 4 + 3]
    assert at(512, 512) == b"\xff\xff\xff" and at(128, 512) == b"\x20\x20\xff" and at(896, 512) == b"\x20\xff\x20" and at(512, 128) == b"\xff\x40\x20" and at(512, 896) == b"\x20\xff\xff" and at(300, 300) == b"\x10\x08\x08"
    a = 0.4
    m = q3view.level((math.cos(a / 2), 0, math.sin(a / 2), 0), (1, 2, 3))
    ahead = q3view.turned((math.cos(a / 2), 0, math.sin(a / 2), 0), (0, 0, -1.5))
    assert all(abs(m[4 * i + 3] - (1, 2, 3)[i] - ahead[i]) < 1e-9 for i in range(3)) and abs(m[0] - math.cos(a)) < 1e-9 and abs(m[2] - math.sin(a)) < 1e-9
    with tempfile.TemporaryDirectory() as room:
        for name in ("POSE", "WARP", "ASK", "PATTERN", "STILL", "HIDDEN", "RATE", "EYES", "NOTICE", "WHY"):
            setattr(q3check, name, f"{room}/{name}")
        q3check.SHOT = f"{room}/shot%d"
        source = Path(PROJECT / "port/q3check").read_text()
        q3check.__dict__["open"] = lambda p, *a, **k: open(f"{room}/place" if p == "/dev/shm/q3pattern" else p, *a, **k)
        Path(room, "place").write_text("1 0 0 0 0 1 0 1.6 0 0 1 -1.5")
        Path(room, "POSE").write_bytes(pose(3, (0.1, 1.5, 0.2)).ljust(4096, b"\0"))
        Path(room, "WARP").write_bytes(bytes(32) + struct.pack("<2dQ", 0.037, 8.5, 1000) + bytes(4040))
        q3look.jpeg = lambda w, h, pixels, path, quality=75: Path(path).write_bytes(b"x" * (len(pixels) == w * h * 4))
        seen, going = [], [True]
        def layer():
            while going[0]:
                if os.path.exists(f"{room}/ASK"):
                    n = Path(room, "ASK").read_text()
                    if n:
                        os.unlink(f"{room}/ASK")
                        seen.append((n, Path(room, "PATTERN").read_text() if os.path.exists(f"{room}/PATTERN") else ""))
                        data = struct.pack("<5I", q3check.MAGIC, 8, 4, 2, 1).ljust(24, b"\0") + struct.pack("<8d", 5.0, 1, 0, 0, 0, 0.1, 1.5, 0.2) + bytes(8) + struct.pack("<9f", 1, 0, 0, 0, 1, 0, 0, 0, 1)
                        Path(room, "part").write_bytes(data.ljust(256, b"\0") + bytes(8 * 4 * 4))
                        os.rename(f"{room}/part", f"{room}/shot{n}")
                time.sleep(0.002)
        thread = threading.Thread(target=layer)
        thread.start()
        q3check.time = types.SimpleNamespace(monotonic=time.monotonic, sleep=lambda s: time.sleep(s / 50))
        speed = q3check.speed
        q3check.speed = lambda s: speed(0.2)
        folder = Path(room, "out")
        folder.mkdir()
        try:
            q3check.main(str(folder))
        finally:
            going[0] = False
            thread.join()
        result = json.loads((folder / "check.json").read_text())
        assert len(result["shots"]) == 15 and all(s and s["ok"] and s["q"] == [1, 0, 0, 0] and s["p"][1] == 1.5 and s["turn"][8] == 1 for s in result["shots"]), result["shots"][:2]
        assert [p for _, p in seen].count("world") == 12 and len(result["speeds"]) == 6 and result["speeds"][0]["gpu"] == 8.5
        assert len((folder / "head.txt").read_text().splitlines()) > 20 and (folder / "picture14.jpg").stat().st_size == 1
        assert not any(os.path.exists(f"{room}/{n}") for n in ("ASK", "PATTERN", "STILL", "HIDDEN", "RATE", "EYES"))
        assert "/run/q3s" in source


def test_level():
    q3level, q3view, q3room = program("q3level"), program("q3view"), program("q3room")
    def turn(axis, degrees):
        h = math.radians(degrees) / 2
        return tuple([math.cos(h)] + [math.sin(h) if i == axis else 0.0 for i in range(3)])
    def mul(a, b):
        return (a[0] * b[0] - a[1] * b[1] - a[2] * b[2] - a[3] * b[3], a[0] * b[1] + a[1] * b[0] + a[2] * b[3] - a[3] * b[2],
                a[0] * b[2] - a[1] * b[3] + a[2] * b[0] + a[3] * b[1], a[0] * b[3] + a[1] * b[2] - a[2] * b[1] + a[3] * b[0])
    q = mul(turn(1, 40), turn(0, -12))
    for undo in (q3level.untrimmed, q3view.untrimmed):
        assert max(abs(x - y) for x, y in zip(undo(mul(q, turn(0, -7.5)), 7.5), q)) < 1e-9 and undo(q, 0.0) == q
    offset, leaning, moments = (0.1, -0.05, 0.08), 2.0, []
    for i in range(40):
        q = mul(turn(1, -90 + 4.5 * i), mul(turn(0, -20 + (i * 7) % 30), turn(2, (i * 5) % 11 - 5)))
        true_up = (0.0, math.cos(math.radians(leaning)) * q3level.G, -math.sin(math.radians(leaning)) * q3level.G)
        rows = q3level.rows(q)
        moments.append((0, q, [sum(rows[j][k] * true_up[j] for j in range(3)) + offset[k] for k in range(3)]))
    size, towards, found = q3level.fit(moments)
    assert abs(size - leaning) < 0.15 and abs(towards) < 5 and max(abs(a - b) for a, b in zip(found, offset)) < 0.03, (size, towards, found)
    data = struct.pack("<Q7h", 1, 1, 2, 3, 4, 5, 6, 7)
    stream = bytes([3, 21, 0]) + bytes(18) + bytes([0x50, 0, 22]) + data + bytes([3, 21, 1]) + bytes(18 + 8) + bytes([2, 12, 0]) + bytes(9) + bytes([0x8f, 0, 2]) + b"ab"
    assert list(q3level.records(stream)) == [(0x50, data), (0x8f, b"ab")] and list(q3level.records(stream[:30])) == []
    files, told = {}, []
    leveler = q3room.Leveler(lambda text, seconds: told.append(text), files.__setitem__, 0.0)
    look = lambda tilt=0.0, pressed=0: types.SimpleNamespace(tilt=tilt, pressed=pressed)
    leveler.begin(10.0)
    leveler.step(look(), 11.0)
    leveler.step(look(1.0), 11.1)
    leveler.step(look(1.0), 11.2)
    leveler.step(look(1.0), 11.5)
    assert files[q3room.PITCH] == "1.0\n" and "+1.0 degrees" in told[-1], (files, told)
    leveler.step(look(-1.0), 12.0)
    assert files[q3room.PITCH] == "0.5\n"
    leveler.step(look(0, q3room.B), 12.1)
    assert files[q3room.PITCH] == "0.0\n" and leveler.on
    leveler.step(look(0, q3room.A), 12.2)
    assert not leveler.on


def test_last_words():
    asked = []
    keep = boot.run, boot.new_log
    with tempfile.TemporaryDirectory() as room:
        try:
            boot.new_log = lambda name: Path(room)
            boot.run = lambda cmd, timeout=30: (asked.append(cmd), (0, "== /sys/fs/pstore/console-ramoops-0\nPanic\nro.serialno: ABC123\n"))[1]
            assert boot.last_words("adb", "S") == Path(room)
            text = Path(room, "last-restart.txt").read_text()
            assert "Panic" in text and "ABC123" not in text
            boot.run = lambda cmd, timeout=30: (124, "")
            assert boot.last_words("adb", "S") is None
        finally:
            boot.run, boot.new_log = keep
    assert asked[0][:4] == ["adb", "-s", "S", "shell"] and not re.search(r"\b(rm|dd|mv|reboot|mount)\b|>\s*/", asked[0][4])


def test_power_button():
    space = {"__name__": "buttons"}
    exec(compile(installed("q3sbuttons").split("\nif __name__")[0], "buttons", "exec"), space)
    done = []
    exists, reads = set(), {}
    real = os.path.exists
    space.update(menu=lambda verb: done.append(verb), bg=lambda f, *a: done.append((f.__name__, *a)), log=lambda text: None,
                 ui=lambda: [], vr_up=lambda: reads.get("vr", False), rd=lambda path, default="": reads.get(path, default))
    try:
        os.path.exists = lambda path: path in exists
        press = lambda: (done.clear(), space["act"]("tap"), list(done))[2]
        assert press() == [("go_to_sleep",)]
        exists.add("/opt/q3s/quest3")
        assert press() == [("steam_url", "steam://longpowerpress")]
        reads["/tmp/q3svr/state"] = "starting"
        assert press() == []
        reads["vr"] = True
        assert press() == ["dash"]
        exists.add("/var/lib/q3s/tapsleep")
        assert press() == [("go_to_sleep",)]
    finally:
        os.path.exists = real


def test_sleep_keeps_panels():
    text = installed("q3ssleep")
    part = text[text.index("    def crtc_off("):text.index("    def crtc_used(")]
    space = {"os": os, "drm_props": lambda *a: {"ACTIVE": (7, 1)}, "drm_atomic": lambda fd, what, modeset=False: changed.append(what)}
    exec("class Sleep:\n" + part, space)
    with tempfile.TemporaryDirectory() as room:
        for quest3 in (False, True):
            changed = []
            space["drm_atomic"] = lambda fd, what, modeset=False: changed.append(what)
            s = space["Sleep"]()
            s.undo, s.p, s.log, s.save_undo = {"crtc": None}, lambda path: room + path, lambda *a, **k: None, lambda: None
            if quest3:
                Path(room, "opt/q3s").mkdir(parents=True)
                Path(room, "opt/q3s/quest3").touch()
            s.crtc_off(3, 155)
            assert (changed, s.undo["crtc"]) == (([], None) if quest3 else ([[[155, [[7, 0]]]]], [155, 7]))


def test_larger_disk():
    keep = q3s_serve.KEEP_FREE, q3s_serve.LARGEST
    block = q3s_serve.BLOCK
    with tempfile.TemporaryDirectory() as room:
        path = os.path.join(room, "disk.img")
        image = os.urandom(8 * block)
        Path(path).write_bytes(image)
        try:
            q3s_serve.KEEP_FREE, q3s_serve.LARGEST = 0, q3s_serve.GIB + len(image)
            disk = q3s_serve.Disk(path, grow=True)
            assert disk.size == len(image) + q3s_serve.GIB and os.stat(path + ".more").st_blocks <= 16
            assert ".truncate(" not in (PROJECT / "tools" / "q3s_serve.py").read_text()
            new = os.urandom(4 * block)
            disk.write(6 * block, new)
            disk.write(disk.size - block, new[:block])
            disk.flush()
            q3s_serve.KEEP_FREE = 1 << 60
            again = q3s_serve.Disk(path, grow=True)
            assert again.size == disk.size and bytes(again.read(5 * block, 6 * block)) == image[5 * block:6 * block] + new + bytes(block)
            assert bytes(again.read(again.size - block, block)) == new[:block]
            assert again.valid(again.size - block, block) and not again.valid(again.size, block)
            assert Path(path).read_bytes() == image
        finally:
            q3s_serve.KEEP_FREE, q3s_serve.LARGEST = keep
    root = steamos_files()["etc/q3s"][0].decode()
    assert "btrfs filesystem resize max /" in root


def test_panel_supply():
    init = steamos_files()["init"][0].decode()
    assert init.index("grep -qx display_panel_vsp_en") < init.index('left="msm_drm.ko $left"') < init.index("serial console")


def test_bluetooth_switch():
    text = steamos_files()["etc/q3s-hardware"][0].decode()
    part = text[text.index("  K() { echo"):text.index("bt 0; sleep 1\nexec")].rsplit("fi\n", 1)[0]
    with tempfile.TemporaryDirectory() as room:
        symbols, switch, chip = Path(room, "kallsyms"), Path(room, "on"), Path(room, "debug/bluetooth/hci0")
        symbols.write_text("0 t other\n")
        Path(room, "attach").write_text(f"#!/bin/sh\necho attach >> {room}/calls\nmkdir -p {chip}/ibs; echo 0 > {chip}/ibs/stalls\nexec sleep 100\n")
        Path(room, "attach").chmod(0o755)
        for a, b in (("> /dev/kmsg", f">> {room}/log"), ("/var/lib/q3s/bluetooth", str(switch)), ("/sys/kernel/debug", f"{room}/debug"),
                     ("/proc/kallsyms", str(symbols)), ("/usr/bin/q3sbtattach /dev/ttyHS0 8", f"{room}/attach"), ("mountpoint -q", "true"), ("sleep 2", "sleep 0.05"), ("sleep 1;", "")):
            assert a in part, a
            part = part.replace(a, b)
        said = lambda: Path(room, "log").read_text()

        def until(true):
            end = time.time() + 10
            while not true():
                assert time.time() < end, said()
                time.sleep(0.02)

        run = subprocess.Popen(["bash", "-c", f"bt() {{ echo bt $1 >> {room}/calls; }}\n" + part], start_new_session=True, stderr=subprocess.DEVNULL)
        try:
            until(lambda: Path(room, "log").exists() and "is off" in said())
            switch.touch()
            until(lambda: "newer kernel" in said() and not switch.exists())
            symbols.write_text("0 t adv_refused\n")
            switch.touch()
            until(lambda: "is on" in said() and Path(chip, "ibs/stalls").exists())
            calls = lambda: Path(room, "calls").read_text().split("\n")
            Path(chip, "ibs/stalls").write_text("1\n")
            until(lambda: "stopped answering, starting it again (1)" in said() and calls().count("attach") == 2)
            assert "bt 1" in calls()
            time.sleep(0.5)
            assert "again (2)" not in said()
            switch.unlink()
            until(lambda: said().count("is off") == 2)
            Path(room, "attach").write_text(f"#!/bin/sh\necho attach >> {room}/calls\n")
            switch.touch()
            until(lambda: "again and again" in said() and not switch.exists())
        finally:
            os.killpg(run.pid, 9)
            run.wait()
    assert "'bluetooth': ['/bin/sh'" in steamos_files()["etc/q3s-remote"][0].decode()


def test_headset_waits_for_disk():
    sent = []
    keep = boot.ROOT, boot.send
    with tempfile.TemporaryDirectory() as room:
        for folder in ("tools", "steamos", "log"):
            Path(room, folder).mkdir()
        server = Path(room, "tools/q3s_serve.py")
        try:
            boot.ROOT = Path(room)
            boot.send = lambda *a: sent.append(time.monotonic())
            server.write_text("import os, time\ntime.sleep(1)\nopen(os.environ['Q3_READY'], 'w').close()\ntime.sleep(0.5)\n")
            begun = time.monotonic()
            boot.steamos("fastboot", "S", Path(room, "x.img"), Path(room, "log"))
            assert len(sent) == 1 and sent[0] - begun >= 1 and not os.listdir(Path(room, "log"))
            server.write_text("raise SystemExit(1)\n")
            try:
                boot.steamos("fastboot", "S", Path(room, "x.img"), Path(room, "log"))
                raise AssertionError("started without a disk")
            except SystemExit as e:
                assert "did not start" in str(e) and len(sent) == 1
        finally:
            boot.ROOT, boot.send = keep


def test_tracker_stays_in_memory():
    q3hold = program("q3hold")
    child = subprocess.Popen([sys.executable, "-c", "import threading, time\nt = threading.Thread(target=time.sleep, args=(60,), daemon=True)\nt.start()\nopen(f'/proc/self/task/{t.native_id}/comm', 'w').write('streamloop0')\nprint('ready', flush=True)\ntime.sleep(60)"], stdout=subprocess.PIPE)
    try:
        assert child.stdout.readline() == b"ready\n"
        hold = q3hold.Hold()
        hold.step([child.pid])
        seen, size = len(hold.maps), hold.size
        if os.geteuid() == 0:
            assert seen > 3 and 1 << 20 < size < 40 << 20 and len(hold.threads) == 1, (seen, size, hold.threads)
            assert os.sched_getscheduler(int(next(iter(hold.threads)))) == os.SCHED_FIFO and os.sched_getscheduler(child.pid) == os.SCHED_OTHER
        hold.step([child.pid, 999999999])
        assert len(hold.maps) == seen and size <= hold.size < size + (1 << 20)
        assert list(q3hold.runs({1, 2, 3, 9, 30})) == [(1, 3), (9, 1), (30, 1)] and list(q3hold.runs({5, 8})) == [(5, 4)] and not list(q3hold.runs(set()))
        locked = int(re.search(r"VmLck:\s+(\d+)", Path("/proc/self/status").read_text())[1])
        assert locked >= size // 1024
    finally:
        child.kill()
        child.wait()
        q3hold.libc.munlockall()
    inner = steamos_files()["etc/q3tracker/island-inner.sh"][0].decode()
    assert "etc/q3tracker/q3hold" in steamos_files() and "q3hold ${PID[@]}" in inner and "--core=1:1" in inner
    part = inner[inner.index("R=/run/q3s-island;"):inner.index("log() {")]
    with tempfile.TemporaryDirectory() as room:
        for a, b in (("/run/q3s", f"{room}/run/q3s"), ("/var/log/q3s", f"{room}/log"), ("/opt/q3s/quest3", f"{room}/quest3")):
            part = part.replace(a, b)
        Path(room, "log").mkdir()
        Path(room, "quest3").touch()
        os.symlink(f"{room}/gone", f"{room}/log/island-0101-000000")
        end = inner[inner.index('  [ -z "$SAVED" ] ||'):inner.index("abort() {")]
        out = subprocess.run(["bash", "-c", part + 'echo hello > $O/run.txt; cat $SAVED/run.txt; readlink $SAVED; finish() {\n' + end + '\nfinish; [ ! -e $O ] && [ ! -L $SAVED ] && cat $SAVED/run.txt'], capture_output=True, text=True, timeout=30)
        lines = out.stdout.split()
        assert out.returncode == 0 and lines[0] == lines[2] == "hello" and lines[1].startswith(f"{room}/run/q3s-log/island-") and len(os.listdir(f"{room}/log")) == 1, out


def test_game_report():
    text = (PROJECT / "port" / "q3tracking").read_text()
    with tempfile.TemporaryDirectory() as room:
        steam = Path(room, "home/.local/share/Steam")
        player = steam / "steamapps/compatdata/1533390/pfx/drive_c/users/steamuser/AppData/LocalLow/Some Company/Some Game"
        for folder in (player, steam / "logs", steam / "steamapps/common/Some Game", Path(room, "home/q2proton"), Path(room, "logs"), Path(room, "run")):
            folder.mkdir(parents=True)
        (player / "Player.log").write_text("Initialize engine 76561190000000001 [U:1:1234]\n")
        (steam / "logs/console-linux.txt").write_text("game started\n")
        (steam / "logs/vrclient_Some Game.txt").write_text("spaces\n")
        (steam / "logs/vrclient_game.txt").write_text("vr\n")
        (steam / "logs/connection_log.txt").write_text("private\n")
        Path(room, "tmp").mkdir()
        Path(room, "tmp/q2vrdisplay-77.log").write_text("ext-image\n")
        Path(room, "home/q2proton/steam-1.log").write_text("err:module\n")
        script = text.replace("/var/log/q3s", f"{room}/logs").replace("/run/q3s", f"{room}/run").replace("/dev/kmsg", "/dev/null")
        script = script.replace("case ${1:-} in", f"send() {{ cp -r \"$1\" {room}/sent; }}\ncase ${{1:-}} in")
        Path(room, "tracking").write_text(script)
        out = subprocess.run(["bash", f"{room}/tracking", "game"], env={**os.environ, "Q3_HOME": f"{room}/home", "Q3_TMP": f"{room}/tmp"}, capture_output=True, text=True, timeout=60)
        sent = {str(p.relative_to(f"{room}/sent")): p.read_text(errors="replace") for p in Path(room, "sent").rglob("*") if p.is_file()}
        assert out.returncode == 0 and "done" in out.stdout, out
        log = next(v for k, v in sent.items() if k.endswith("Player.log"))
        assert log == "Initialize engine STEAMID [STEAMID]\n" and "err:module" in sent["game/steam-1.log"], sent.keys()
        assert sent["steam/console-linux.txt"] and "steam/vrclient_game.txt" in sent and not any("connection" in k for k in sent)
        assert sent["system/q2vrdisplay-77.log"] == "ext-image\n"
        assert "Some Game" in sent["steam/installed.txt"] and {"system/programs.txt", "system/memory.txt"} <= set(sent)
    assert "PROTON_LOG=+process" in steamos_files()["init.q3s"][0].decode("utf-8", "replace")
    assert "Q2VR_GAMELINEAR=0" in steamos_files()["init.q3s"][0].decode("utf-8", "replace") and b"/tmp/q3gamelinear" in steamos_files()["usr/share/q3svr/libq2vrdisplay.so"][0]
    assert "'game': ['systemd-run'" in steamos_files()["etc/q3s-remote"][0].decode()


def test_programs_load():
    space = {}
    exec((PROJECT / "base/tools/test_driver_load.py").read_text().split("\nneed, give =")[0].replace("Path(__file__)", "Path('.')"), space)
    checked = 0
    for name, (data, mode) in steamos_files().items():
        if data[:6] != b"\x7fELF\x02\x01" or name.endswith(".ko") or b".dynsym\0" not in data:
            continue
        need, _ = space["dynsyms"](data)
        assert not [n for n in need if n.startswith("__aarch64_")], (name, need)
        if name.endswith("libq2vrdisplay.so"):
            libc = set(re.findall(r"\bS\((\w+)\)", (PROJECT / "base/image/src/layer/libcstub.c").read_text()))
            assert need and need <= libc, need - libc
        checked += 1
    assert checked >= 6, checked


def test_memory_for_games():
    files = steamos_files()
    code = files["etc/q3memory"][0].decode()
    root = files["etc/q3s"][0].decode()
    assert "ExecStart=/opt/q3s/memory" in root and "../q3s-memory.service" in root and "cp /etc/q3memory $Q/memory" in root
    assert "/run/q3sgame" in code and "'/run/q3sgame'" in installed("q3svraffinity") and "'/tmp/q3menu'" in installed("q3svraffinity") and "'/tmp/q3menu'" in installed("q3svrdash")
    space = {"__name__": "memory"}
    exec(compile(code, "q3memory", "exec"), space)
    said = []
    space["say"] = said.append
    space["Report"]().step()
    assert len(said) == 3 and said[0].startswith("of ") and "waiting:" in said[2], said
    writes, runs, free = [], [], {"MemAvailable": 900}
    stats = {"zram1": (2000, 800, 0)}
    space["write"] = lambda path, value: writes.append((path.rsplit("/", 1)[1], str(value)))
    space["run"] = lambda *c: runs.append(c) or "/dev/loop5"
    space["area"] = lambda device: stats["zram1"]
    space["meminfo"] = lambda: free
    real, exists = space["read"], os.path.exists
    space["read"] = lambda path, default="": "1\n" if path.endswith("hot_add") else real(path, default)
    with tempfile.TemporaryDirectory() as folder:
        space["FILE"], space["OFF"], space["KEEP_FREE"], space["SIZE"] = folder + "/spill.img", folder + "/nospill", 0, 1 << 20
        try:
            os.path.exists = lambda path: path == "/dev/zram1" or exists(path)
            spill = space["Spill"]()
            spill.start()
        finally:
            os.path.exists = exists
        assert spill.on and spill.device == "zram1", said
        order = [name for name, _ in writes]
        assert order.index("backing_dev") < order.index("disksize") and ("swapon", "-p", "200", "/dev/zram1") in runs
        writes.clear()
        spill.step()
        assert writes == [("idle", "all")]
        writes.clear()
        spill.step()
        assert [w[0] for w in writes] == ["writeback_limit", "writeback", "idle"] and writes[0][1] == "102400"
        writes.clear()
        free["MemAvailable"] = 3000
        spill.step()
        assert writes == [("idle", "all")]
        free["MemAvailable"] = 1000
        spill.stop()
        assert spill.on
        stats["zram1"] = (100, 50, 20)
        spill.stop()
        assert not spill.on and runs[-1] == ("swapoff", "/dev/zram1")
        broken = space["Spill"]()

        def fail(*c):
            raise OSError("no such thing")
        space["run"] = fail
        broken.start()
        broken.start()
        assert broken.failed and not broken.on and "not used for memory" in said[-1]
        open(space["OFF"], "w").close()
        off = space["Spill"]()
        off.start()
        assert not off.on and not off.failed


def test_menu_goes_first():
    space = {"__name__": "places"}
    real = os.path.exists
    try:
        os.path.exists = lambda p: p == "/opt/q3s/quest3" or real(p)
        exec(compile(installed("q3svraffinity").split("if __name__ ==")[0], "places", "exec"), space)
    finally:
        os.path.exists = real
    with tempfile.TemporaryDirectory() as folder:
        def program(pid, command, environ=b""):
            task = Path(folder, str(pid), "task", str(pid))
            task.mkdir(parents=True)
            Path(folder, str(pid), "cmdline").write_bytes(command)
            Path(folder, str(pid), "environ").write_bytes(environ)
            (task / "comm").write_text("main\n")
            (task / "stat").write_text(f"{pid} (main) S " + " ".join(["0"] * 40))
        program(10, b"/x/steamrtarm64/steamwebhelper\0--type=renderer\0")
        program(11, b"/opt/steamvr/bin/linuxarm64/vrcompositor\0")
        program(12, b"Z:\\Gorilla Tag.exe\0", b"SteamGameId=1533390\0")
        cores, nice, menu = {}, {}, [False]
        places = space["Places"](proc=folder, put=lambda t, c: cores.__setitem__(t, set(c)), get=lambda t: set(range(6)), nice=nice.__setitem__, menu=lambda: menu[0])
        for _ in range(4):
            places.step()
        assert cores[10] == {0, 1} and cores[11] == {2, 3, 4, 5} and 10 not in nice, (cores, nice)
        menu[0] = True
        places.step()
        assert cores[10] == set(range(6)) and nice[10] == -5 and nice[11] == -10
        menu[0] = False
        places.step()
        assert cores[10] == {0, 1} and nice[10] == 0


def test_game_speed():
    files = steamos_files()
    text = {n: files[n][0].decode("utf-8", "replace") for n in ("init.q3s", "etc/q3s", "etc/q3s-hardware")}
    driver = [n for n in files if re.fullmatch(r"usr/share/q3svr/ntsync-\S+\.ko", n)]
    assert len(driver) == 1 and b"vermagic=" + driver[0][len("usr/share/q3svr/ntsync-"):-3].encode() + b" " in files[driver[0]][0]
    assert "cp /usr/share/q3svr/ntsync-$(uname -r).ko" in text["init.q3s"] and "ln -sf ../q3s-vraffinity.service" in text["etc/q3s"]
    space = {"__name__": "places"}
    real = os.path.exists
    try:
        os.path.exists = lambda p: p == "/opt/q3s/quest3" or real(p)
        exec(compile(installed("q3svraffinity").split("if __name__ ==")[0], "places", "exec"), space)
    finally:
        os.path.exists = real
    assert space["QUEST3"] and set(space["COMP"]) == {2, 3, 4, 5} == set(space["FAST"])
    assert set(space["cpus"]("gpu", "steamwebhelper", True)) == {0, 1} and set(space["cpus"]("gpu", "steamwebhelper")) == set(range(6))
    clean = installed("q3sshmclean")
    space = {}
    exec("import ctypes, os\nclass Idle:" + clean.split("\nclass Idle:", 1)[1].split("\nidle = Idle()", 1)[0], space)
    child = subprocess.Popen([sys.executable, "-c", "import time; x = bytearray(b'a' * (60 << 20)); print('ready', flush=True); time.sleep(60); print(len(x))"], stdout=subprocess.PIPE)
    try:
        assert child.stdout.readline() == b"ready\n"
        idle = space["Idle"]()
        idle.PAGES = (Path(f"/proc/{child.pid}/comm").read_text().strip(),)
        if os.geteuid() == 0:
            assert str(child.pid) in [p for p, _, _ in idle.room("1")]
        assert child.poll() is None
    finally:
        child.kill()
        child.wait()
    assert "lru_gen/enabled" in text["etc/q3s-hardware"] and "q3s-game: " in text["etc/q3s-hardware"]


def test_loading_picture():
    files = steamos_files()
    code, art = files["etc/q3loading"][0].decode(), files["etc/q3loading.gz"][0]
    root, start = files["etc/q3s"][0].decode(), files["init"][0].decode()
    assert "ExecStart=/opt/q3s/loading" in root and "../q3s-loading.service $W/sysinit.target.wants/" in root
    assert '"/run/q3sloading"' in code and "'/run/q3sloading'" in installed("q3skms")
    space = {"__name__": "loading"}
    exec(compile(code, "q3loading", "exec"), space)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder, "loading.gz")
        path.write_bytes(art)
        parts = space["patches"](str(path), 144, 21.0)
    packed = space["pack"](parts)
    assert len(parts) == 41 and all(parts)
    kms = installed("q3skms")
    there = {"struct": struct}
    exec(kms[kms.index("def loading_parts("):kms.index("\ndef ", kms.index("class Bar:"))], there)
    read = there["loading_parts"](packed)
    assert read == parts
    wide, high, pitch = 4128, 2208, 4128 * 4 + 64
    screen, now = bytearray(pitch * high), [5.0]

    class Screen(bytearray):
        def close(self):
            pass
    screen = Screen(pitch * high)
    bar = there["Bar"](screen, wide, pitch, read, 50, lambda: now[0])
    assert bar.done == 1
    lit = [y for y in range(high) if any(screen[y * pitch:y * pitch + wide * 4])]
    assert 700 < lit[0] and lit[-1] < 1500
    for left, right in ((0, 2064), (2064, 4128)):
        columns = [x for x in range(left, right, 4) if any(screen[y * pitch + x * 4] for y in range(lit[0], lit[-1], 4))]
        middle = (columns[0] + columns[-1]) / 2 - left
        assert abs(middle - (1032 - 144 if left else 1032 + 144)) < 70, (left, middle)
    now[0] = 27.5
    bar.step()
    assert 18 <= bar.done <= 22
    now[0] = 500
    bar.step()
    assert bar.done == 40
    with tempfile.TemporaryDirectory() as folder:
        there["LOADTIME"] = folder + "/loadtime"
        assert there["loading_time"]() == 50
        now[0] = 47.6
        bar.end(True)
        assert there["loading_time"]() == 47
    assert "start_screen" in start and "quest3_log=1" in start and "quest3_log=1" in root


def test_start_video():
    files = steamos_files()
    code, root, kms = files["etc/q3movie"][0].decode(), files["etc/q3s"][0].decode(), installed("q3skms")
    assert "cp /etc/q3movie $Q/movie" in root and "../q3s-startmovie.service" in root and "'/opt/q3s/movie'" in kms
    assert '"/var/lib/q3s/nostartmovie"' in code and "'/var/lib/q3s/nostartmovie'" in kms
    space = {"__name__": "movie"}
    exec(compile(code, "q3movie", "exec"), space)
    with tempfile.TemporaryDirectory() as folder:
        steam, own, choice = Path(folder, "movies"), Path(folder, "own"), folder + "/choice"
        steam.mkdir()
        own.mkdir()
        space["OWN"] = str(own)
        pick = lambda: space["choose"]((str(own), str(steam)), choice)
        assert pick() is None
        for name in ("deck_suspend.webm", "bigpicture_startup.webm", "library.css"):
            (steam / name).touch()
        assert pick().endswith("bigpicture_startup.webm")
        (steam / "steamframe_startup_450x450.webm").touch()
        assert pick().endswith("steamframe_startup_450x450.webm")
        (own / "deck_startup.webm").touch()
        assert pick() == str(own / "deck_startup.webm")
        Path(choice).write_text(str(steam / "bigpicture_startup.webm") + "\n")
        assert pick().endswith("bigpicture_startup.webm")
        Path(choice).write_text("/gone.webm\n")
        assert pick() == str(own / "deck_startup.webm")
        found = space["search"]((folder,))
        assert [Path(p).name for p in found] == ["bigpicture_startup.webm", "steamframe_startup_450x450.webm", "deck_startup.webm"], found
        if not shutil.which("ffmpeg"):
            return
        clip = folder + "/clip.webm"
        make = subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=red:s=640x400:r=30:d=0.5", "-c:v", "libvpx-vp9", clip])
        if make.returncode:
            return
        pitch, high = 4128 * 4 + 64, 2208
        fresh = lambda: [(bytearray(pitch * high), k) for k in range(3)]
        buffers = fresh()
        voice = types.SimpleNamespace(ready=threading.Event(), go=threading.Event(), stop=threading.Event())
        movie = space["Movie"](clip, buffers, pitch, 144, 21.0, sound=voice)
        time.sleep(1)
        assert movie.step(time.monotonic()) is None and not voice.go.is_set()
        voice.ready.set()
        end, order = time.monotonic() + 60, []
        while not movie.over and time.monotonic() < end:
            step = movie.step(time.monotonic())
            if step:
                order.append(step[0])
                if len(order) == 5:
                    picture = bytes(buffers[step[0]][0])
                movie.release(step[1])
            else:
                time.sleep(0.002)
        assert movie.over and len(order) == 15 and voice.go.is_set(), order
        movie.close()
        assert not voice.stop.is_set()
        row = high // 2 * pitch
        red = [x for x in range(4128) if picture[row + x * 4 + 2] > 200]
        right, left = [x for x in red if x < 2064], [x for x in red if x >= 2064]
        assert abs((right[0] + right[-1]) / 2 - (1032 + 144)) < 4 and abs((left[0] + left[-1]) / 2 - (2064 + 1032 - 144)) < 4, (right[0], right[-1], left[0], left[-1])
        early = space["Movie"](clip, fresh(), pitch, 144, 21.0, sound=voice)
        early.close()
        assert (early.process is None or early.process.returncode is not None) and not early.thread.is_alive() and voice.stop.is_set()
        assert space["shape"](clip) == (800, 500) and space["shape"]("/x/steamframe_startup_450x450.webm") == (562, 562)
        ready = folder + "/prepared"
        assert space["prepare"](clip, 144, 21.0, ready) == 15
        whole = space["Cache"](clip, 144, 21.0, ready)
        assert whole.count == 15 and whole.sound == b"" and len(list(whole.frames())) == 15
        for wrong in ((clip, 140, 21.0, ready), (clip, 144, 20.0, ready), (clip, 144, 21.0, folder + "/none")):
            try:
                space["Cache"](*wrong)
                raise AssertionError(wrong)
            except (ValueError, OSError):
                pass
        buffers = fresh()
        quick = space["Movie"](clip, buffers, pitch, 144, 21.0, sound=None, cache=ready)
        order, end = [], time.monotonic() + 60
        while not quick.over and time.monotonic() < end:
            step = quick.step(time.monotonic())
            if step:
                order.append(step[0])
                if len(order) == 5:
                    again = bytes(buffers[step[0]][0])
                quick.release(step[1])
            else:
                time.sleep(0.002)
        quick.close()
        quick.close()
        assert len(order) == 15 and quick.process is None and again == picture
    with tempfile.TemporaryDirectory() as folder:
        pipe = folder + "/sound"
        os.mkfifo(pipe)
        voice = space["Sound"].__new__(space["Sound"])
        voice.ready, voice.go, voice.stop, voice.pipe = threading.Event(), threading.Event(), threading.Event(), pipe
        data = bytes([1, 2]) * 19200
        assert voice.direct(data) is False
        heard = []

        def speaker():
            with open(pipe, "rb", buffering=0) as f:
                while part := f.read(3840):
                    heard.append(part)
                    time.sleep(0.002)
        ear = threading.Thread(target=speaker)
        ear.start()
        time.sleep(0.2)
        player = threading.Thread(target=voice.direct, args=(data,))
        player.start()
        assert voice.ready.wait(5) and not any(b"".join(heard))
        voice.go.set()
        player.join(10)
        ear.join(10)
        assert b"".join(heard).lstrip(b"\0") == data


def test_tracking_starts_early():
    files = steamos_files()
    code, root, inner = files["etc/q3ahead"][0].decode(), files["etc/q3s"][0].decode(), files["etc/q3tracker/island-inner.sh"][0].decode()
    assert "../q3s-ahead.service $W/sysinit.target.wants/" in root and "/run/q3s-ahead.ready" in inner and "/run/q3s-ahead.ready" in code
    assert "SteamOS is starting" not in files["init"][0].decode()
    space, q3hold = {"__name__": "ahead"}, program("q3hold")
    exec(compile(code, "q3ahead", "exec"), space)
    assert space["LIST"] == q3hold.LIST and space["META"] == q3hold.META
    with tempfile.TemporaryDirectory() as folder:
        for name, size in (("lib/a.so", 3 << 20), ("lib/unused.so", 2 << 20), ("etc/small.json", 100), ("etc/model.ptl", 1 << 20), ("vendor/dsp/cdsp/chip.so", 1 << 20)):
            path = Path(folder, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(os.urandom(size))
        sizes = space["files"](folder)
        first, later = space["plan"](sizes, {})
        assert len(first) == 5 and not later
        hold = q3hold.Hold()
        info = os.stat(folder + "/lib/a.so")
        hold.names[info.st_dev, info.st_ino] = "/lib/a.so"
        hold.maps[info.st_dev, info.st_ino] = 0, {0, 1, 2, 100}
        hold.names[1, 2] = "/lib/gone.so"
        hold.maps[1, 2] = 0, {5}
        assert hold.note(folder, folder + "/list") == {"/lib/a.so": [(0, 3), (100, 1)]}
        first, later = space["plan"](sizes, space["known"](folder + "/list"))
        assert sorted(first) == [("/etc/small.json", 0, 100), ("/lib/a.so", 0, 3 * 4096), ("/lib/a.so", 100 * 4096, 4096)]
        assert [n for n, _, _ in later] == ["/vendor/dsp/cdsp/chip.so", "/etc/model.ptl"]
        assert space["read"](folder, first) == 100 + 4 * 4096
        Path(folder, "list").write_text("[1]")
        assert space["known"](folder + "/list") == {}


def test_steamvr_stays():
    daemon = installed("q3svrd")
    part = daemon[daemon.index("    rm -f $S/asked; BEGAN="):daemon.index("    if [ -e $S/attach-retry ]; then rm -f")]
    part = part.replace("/opt/q3s/quest3", "$S/quest3").replace("/usr/bin/q3svrtest 0", "game").replace("/run/q3sloaded", "$S/loaded").replace("sleep 3", ":").replace("/proc/uptime", "$S/uptime")

    def go(turns, auto=1):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "quest3").touch()
            lines = [f'S={folder}; AUTO={auto}; NOW=100; L() {{ echo "$*"; }}', 'echo "$NOW.5 1" > $S/uptime',
                     'game() { NOW=$((NOW + LASTS)); echo "$NOW.5 1" > $S/uptime; [ -z "$ASK" ] || touch $S/asked; }']
            for lasts, ask in turns:
                lines += [f"LASTS={lasts}; ASK={ask}; rm -f $S/start", part, '[ -e $S/start ] && echo again || echo desktop']
            return [x for x in subprocess.run(["bash", "-c", "\n".join(lines)], capture_output=True, text=True).stdout.split("\n") if x in ("again", "desktop")]
    assert go([(500, "")]) == ["again"] and go([(500, "1")]) == ["desktop"] and go([(500, "")], 0) == ["desktop"]
    assert go([(10, "")] * 4) == ["again"] * 3 + ["desktop"]
    assert go([(10, ""), (10, ""), (300, ""), (10, ""), (10, "")]) == ["again"] * 5
    dash = installed("q3svrdash")
    space = {}
    exec(dash[dash.index("class First:"):dash.index("\nfirst = First(")], space)
    first = space["First"](0, True)
    assert not first.step(1, False, False, "") and not first.step(2, True, False, "") and first.step(6, True, False, "") and not first.step(9, True, False, "")
    for open_, game in ((True, ""), (False, "1533390")):
        other = space["First"](0, True)
        assert not other.step(1, True, open_, game) and not other.step(9, True, False, "")


def test_live_log():
    import log as live
    game = re.compile(live.GROUPS["game"], re.I)
    assert live.wanted("[ 1.0] q3s-game: 40 pictures a second", game, False) and not live.wanted("[ 1.0] q3s-tracking: x", game, False)
    assert not live.wanted("[ 1.0] q3s-power: blu_max_overlap_us 0", None, False) and live.wanted("[ 1.0] q3s-power: blu_max_overlap_us 0", None, True)
    was = live.ROOT
    with tempfile.TemporaryDirectory() as folder:
        try:
            live.ROOT = Path(folder)
            assert live.newest() is None
            place = Path(folder, "logs", "2026-steamos", "x")
            place.mkdir(parents=True)
            (place / "kernel.log").write_bytes(b"[ 1.0] q3s-game: one\n[ 2.0] q3s-tracking: two\n")
            out = io.StringIO()
            old, sys.stdout = sys.stdout, out
            try:
                live.follow(game, False, once=True)
            finally:
                sys.stdout = old
            assert "one" in out.getvalue() and "two" not in out.getvalue()
        finally:
            live.ROOT = was


def test_direct_start():
    with tempfile.TemporaryDirectory() as d:
        assert "q3s_vrauto" not in make_image.COMMAND["steamos"]
        root = steamos_files()["etc/q3s"][0].decode()
        for name in ("tracking", "room", "view"):
            assert f"$W/q3s-{name}.service" in root and f"../q3s-{name}.service" in root and f"$W/*.wants/q3s-{name}.service" in root
        assert "|| ( cd /run; : > q3sloaded )" in root
        assert "quest3_log=1" in Path(PROJECT / "tools/make_image.py").read_text()


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print(name, "ok")
