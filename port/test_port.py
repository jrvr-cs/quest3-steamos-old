import ctypes
import gzip
import io
import math
import mmap
import os
import re
import socket
import struct
import subprocess
import sys
import tarfile
import tempfile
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
    with tempfile.TemporaryDirectory() as room:
        old = source.replace("if quest3: ALWAYS[", "if False: ALWAYS[")
        assert old != source
        panel, answer, buffers, frames, log = run_display_service(old, room)
        assert answer == b"NOVR\n" and panel.refused and panel.modesets == 1
    with tempfile.TemporaryDirectory() as room:
        panel, answer, buffers, frames, log = run_display_service(source, room)
        assert answer.startswith(b"VRBUF 4 4128 2208 16512 ") and buffers == 4, answer
        assert frames == [[b"D", b"%d" % n] for n in (0, 1, 2, 3, 0)], frames
        assert panel.refused == 0 and panel.modesets == 1
        assert all(len(shown) == 1 for shown in panel.shown)
        assert "desktop display connected: 4128x2208 on planes 71+97+100+103" in log


def installed(name):
    text = steamos_files()["init.q3s"][0].decode("utf-8", "replace")
    found = re.search(r"/usr/bin/" + name + r" <<'(\w+)'\n", text)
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


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print(name, "ok")
