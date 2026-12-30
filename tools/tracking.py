import hashlib
import io
import posixpath
import re
import subprocess
import sys
import tarfile
import time
from array import array

from common import ROOT, find_tool, redact, run
from extras import needed

OUT = ROOT / "extras" / "tracking.tar"
LIMIT = 700_000_000
BIONIC = "/apex/com.android.runtime/lib64/bionic"
SYSTEM = ["/system/lib64", "/system_ext/lib64", BIONIC]
TRACKER = ["/q2/tracklib", *SYSTEM, "/odm/lib64", "/vendor/lib64"]
FIDELITY = SYSTEM + [f"/apex/com.android.{a}/lib64" for a in ("art", "i18n", "os.statsd")]
PROGRAMS = (
    ("system", "/system/bin/servicemanager"),
    ("system", "/system/bin/hwservicemanager"),
    ("system", "/system/bin/dumpsys"),
    ("system", "/system/bin/lshal"),
    ("system", "/system/bin/toolbox"),
    ("system", "/system/bin/hw/android.system.suspend-service"),
    ("system", "/system_ext/bin/hw/vendor.oculus.hardware.telemetry@1.0-service"),
    ("fidelity", "/system_ext/bin/trackingfidelityservice"),
    ("tracker", "/odm/bin/trackingservice libtrackingengines.so libossdk.oculus.so libripcsystem.so libripcmanager.oculus.so"
                " /odm/lib64/libosndk.libripcmanager.lazy.so libripcclient.oculus.so libhzos_trackingclient.meta.so libhzos_trackingclient_internal.meta.so"
                " libdl_android.so libsynx.so libeva.so libhexagon.so libcdsprpc.so /vendor/lib64/hw/android.hardware.graphics.mapper@4.0-impl-qti-display.so"),
    ("vendor", "/vendor/bin/vndservicemanager"),
    ("vendor", "/vendor/bin/cdsprpcd libcdsp_default_listener.so"),
    ("vendor", "/vendor/bin/hw/vendor.qti.hardware.display.allocator-service libadreno_utils.so libcamxexternalformatutils.so"),
    ("vendor", "/odm/bin/hw/vendor.oculus.hardware.sensors@1.0-service libdeviceid.so libxrcameratal.so libxrcamerahal_adapter.so libxrcamerahal.so"
               " libispcontroller.so camera.qcom.so com.qti.chi.override.so com.qti.chiusecaseselector.so libgipp.so libipebpsstriping.so libqmcl.so"
               " libcamxtintlessalgo.so android.hardware.graphics.mapper@4.0-impl-qti-display.so libadreno_utils.so libcamxexternalformatutils.so"),
)
MODELS = "input_tracking iot object_tracking scene_objects tkb facetracking".split()
TREES = """/system/bin/linker64 /system/bin/bootstrap/linker64 /system/bin/getprop /apex/com.android.runtime/bin/linker64
/system/build.prop /system_ext/etc/build.prop /product/etc/build.prop /vendor/build.prop /odm/etc/build.prop
/system/etc/task_profiles.json /system/etc/cgroups.json /vendor/etc/task_profiles.json /system/etc/xrs-hmdconfig.capnp.bin
/system_ext/etc/passwd /system_ext/etc/group /vendor/etc/passwd /vendor/etc/group /odm/etc/passwd /odm/etc/group
/odm/etc/trackingservice.cfg /odm/etc/sensorservice.cfg /odm/etc/thread_priority.cfg /odm/etc/versions_info.txt /odm/etc/build_flags.json
/odm/etc/camera /odm/etc/cameramuxmode /vendor/etc/camera /vendor/etc/peripheralconfig /vendor/lib64/camera /odm/lib64/camera
/vendor/dsp/cdsp /vendor/lib/rfsa/adsp""".split() + [f"/odm/etc/{m}" for m in MODELS]
CALIBRATION = ("calibration/camera_calibration.json calibration/imu_calibration.json calibration/rgb_calibration.json calibration/af_calibration.json"
               " calibration/dtof_calibration.bin calibration/proj_backscatter_limits.txt calibration/online/online_calibration.json"
               " pulsar/pulsar_host_address.bin IPD_MIN IPD_MID IPD_MAX IPD_MIN_ADC IPD_MID_ADC IPD_MAX_ADC").split()
FIRMWARE = re.compile(r"^(cdsp|evass|CAMERA_ICP)\.(mdt|mbn|elf|b\d\d)$|^cdsp[a-z]+\.jsn$")
NEVER = re.compile(r"(?i)/firmware/|syncboss[^/]*\.bin|unwind-|-unwind|_archive|-archive|pdfu|caldera|coulee|jedi|hotplugd|fw_init|board_init"
                   r"|flashswap|vrsensorsctl|fwupdate|fwmgmt|maintenanceboot-service|charging_accessory|\.mbn$|\.tlv$|\.apex$|qsee|smcinvoke|trusted"
                   r"|sensorlock(?!-V\d-ndk\.so$)|keystore|keymint|keymaster|keybox|gatekeeper|attest|devicecert|/persist/")
KEEP = ("android.hidl.", "android.system.suspend", "android.hardware.sensors", "vendor.oculus.hardware.sensors", "vendor.oculus.hardware.telemetry",
        "android.hardware.graphics.allocator", "android.hardware.graphics.mapper", "vendor.qti.hardware.display.allocator", "vendor.qti.hardware.display.mapper")
KEEP_ODM = ("oculus.internal", "horizonos.perception.", "vendor.meta.parfait")
UPDATERS = re.compile(rb"(?i)hotplug|fwupdate|keystore|keymint|qsee|sensorlock|attest")
SAFE = re.compile(r"/[\w./@+,=:-]+")
RIPC_WAIT, RIPC_SHORT = bytes.fromhex("9c7e089b"), bytes.fromhex("1ce179d3")
PRIORITY = b"Failed to set thread priority for thread type"
NOP = 0xD503201F


class Headset:
    def __init__(self, adb, serial):
        self.command = [adb, "-s", serial]

    def shell(self, command):
        return run([*self.command, "shell", command], 180)[1]

    def index(self, roots):
        where = " ".join(roots)
        found = {}
        for line in self.shell(f"find {where} -type f 2>/dev/null").splitlines():
            if SAFE.fullmatch(line.strip()):
                found[line.strip()] = None
        script = f"find {where} -type l 2>/dev/null | while read -r l; do echo \"$l|$(readlink \"$l\")\"; done"
        for line in self.shell(script).splitlines():
            name, _, target = line.strip().partition("|")
            if SAFE.fullmatch(name) and re.fullmatch(r"[\w./@+,=:-]+", target):
                found[name] = target
        return found

    def sizes(self, paths):
        got = {}
        for line in self.shell("stat -L -c '%s %n' " + " ".join(paths) + " 2>/dev/null").splitlines():
            size, _, name = line.strip().partition(" ")
            if size.isdigit():
                got[name] = int(size)
        return got

    def read(self, paths):
        out, group, length = {}, [], 0
        for path in [*paths, None]:
            if path and not (SAFE.fullmatch(path) and ".." not in path.split("/")):
                raise ValueError(path)
            if group and (path is None or length + len(path) > 3000 or len(group) >= 60):
                out.update(self.batch(group))
                group, length = [], 0
            if path:
                group.append(path)
                length += len(path) + 1
        return out

    def batch(self, paths):
        sizes = self.sizes(paths)
        there = [p for p in paths if p in sizes]
        if not there:
            return {}
        done = subprocess.run([*self.command, "exec-out", "cat " + " ".join(there)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=900)
        if len(done.stdout) != sum(sizes[p] for p in there):
            if len(there) == 1:
                raise OSError(f"{there[0]} was not read completely")
            half = len(there) // 2
            return {**self.batch(there[:half]), **self.batch(there[half:])}
        out, at = {}, 0
        for path in there:
            out[path] = done.stdout[at:at + sizes[path]]
            at += sizes[path]
        return out


def segments(data):
    start, size, count = int.from_bytes(data[32:40], "little"), int.from_bytes(data[54:56], "little"), int.from_bytes(data[56:58], "little")
    for n in range(count):
        at = start + n * size
        if int.from_bytes(data[at:at + 4], "little") == 1:
            flags = int.from_bytes(data[at + 4:at + 8], "little")
            offset, address = int.from_bytes(data[at + 8:at + 16], "little"), int.from_bytes(data[at + 16:at + 24], "little")
            yield flags, offset, address, int.from_bytes(data[at + 32:at + 40], "little")


def signed(value, bits):
    return value - (1 << bits) if value >> (bits - 1) else value


def priority_check(data):
    text = data.find(PRIORITY)
    if text < 0 or data.find(PRIORITY, text + 1) >= 0:
        return None
    parts = list(segments(data))
    message = next((text - offset + address for _, offset, address, length in parts if offset <= text < offset + length), None)
    if message is None:
        return None
    hits = set()
    for flags, offset, address, length in parts:
        if not flags & 1 or offset % 4:
            continue
        code = array("I", data[offset:offset + length // 4 * 4])
        if sys.byteorder == "big":
            code.byteswap()
        page = message >> 12
        sites = []
        for n, word in enumerate(code):
            here = address + 4 * n
            if word & 0x1F000000 != 0x10000000:
                continue
            apart = signed((word >> 5 & 0x7FFFF) << 2 | word >> 29 & 3, 21)
            if word >> 31:
                if (here >> 12) + apart != page:
                    continue
                if not any(w & 0xFFC00000 == 0x91000000 and w >> 5 & 31 == word & 31 and w >> 10 & 0xFFF == message & 0xFFF for w in code[n + 1:n + 9]):
                    continue
            elif here + apart != message:
                continue
            sites.append(n)
        starts = set()
        for n in sites:
            begin = next((m for m in range(n, max(0, n - 120), -1) if code[m] & 0xFFC003FF == 0xD10003FF or code[m] & 0xFFC07FFF == 0xA9807BFD), None)
            if begin is not None:
                starts.add(begin)
        callers = [n for n, word in enumerate(code) if word >> 26 == 0x25 and n + signed(word & 0x3FFFFFF, 26) in starts] if starts else []
        for n in sites + callers:
            for m in range(max(1, n - 8000), min(len(code), n + 8000)):
                kind = code[m] & 0xFFF8001F
                if kind not in (0x36000000, 0x37000000) or not any(w & 0xFFFFFC1F == 0xD63F0000 for w in code[max(0, m - 3):m]):
                    continue
                target = m + signed(code[m] >> 5 & 0x3FFF, 14)
                if kind == 0x36000000 and 0 <= n - target <= 48:
                    hits.add((offset + 4 * m, NOP))
                elif kind == 0x37000000 and m < n < target and n - m <= 48:
                    hits.add((offset + 4 * m, 0x14000000 | (target - m)))
    return hits.pop() if len(hits) == 1 else None


def manifest(path, text):
    keep = KEEP + (KEEP_ODM if path.startswith("/odm/") or path.endswith(("/memorybroker_manifest.xml", "/trackingfidelity_manifest.xml")) else ())

    def chosen(match):
        name = re.search(r"<name>\s*([^<\s]+)", match[0])
        return match[0] if name and name[1].startswith(keep) else ""

    return re.sub(r"<hal\b.*?</hal>\s*", chosen, text, flags=re.S)


def collect(headset, say=print):
    vndk = sorted(headset.shell("ls -d /apex/com.android.vndk.v* 2>/dev/null").split())
    vndk = [v for v in vndk if "@" not in v] or vndk
    vndk = vndk[-1] if vndk else "/apex/com.android.vndk.v34"
    vendor = ["/odm/lib64", "/vendor/lib64", f"{vndk}/lib64", "/odm/lib64/hw", "/vendor/lib64/hw", BIONIC, "/system/lib64"]
    places = {"system": SYSTEM, "fidelity": FIDELITY, "tracker": TRACKER, "vendor": vendor}
    apexes = ["/apex/com.android.runtime", vndk, *(f"/apex/com.android.{a}" for a in ("art", "i18n", "os.statsd"))]
    have = headset.index(["/system/lib64", "/system/bin", "/system/etc", "/system_ext/lib64", "/system_ext/bin", "/system_ext/etc", "/product/etc",
                          "/vendor/lib64", "/vendor/bin", "/vendor/etc", "/vendor/dsp", "/vendor/lib/rfsa", "/odm/lib64", "/odm/bin", "/odm/etc",
                          "/system/build.prop", "/vendor/build.prop", *apexes])
    if "/odm/bin/trackingservice" not in have or not any(p.endswith("/libtrackingengines.so") for p in have):
        raise SystemExit("Meta's tracking program is not readable on this headset. Position tracking cannot be set up.")
    client = next((p for p in ("/system_ext/lib64/libripcclient.oculus.so", "/system/lib64/libripcclient.oculus.so") if p in have), None)
    if client:
        have["/q2/tracklib/libripcsystem.so"] = client
    if "/odm/lib64/libripcmanager.oculus.so" in have:
        have["/q2/tracklib/libripcmanager.oculus.so"] = "/odm/lib64/libripcmanager.oculus.so"
    files, links, left_out, lost = {}, {}, set(), set()

    def real(path):
        for _ in range(12):
            if NEVER.search(path):
                left_out.add(path)
                return None
            if path not in have:
                return None
            if have[path] is None:
                return path
            links[path] = have[path]
            path = posixpath.normpath(posixpath.join(posixpath.dirname(path), have[path]))
        return None

    def fetch(paths):
        paths = sorted({p for p in paths if p} - set(files))
        got = headset.read(paths)
        files.update(got)
        lost.update(set(paths) - set(got))

    for place, line in PROGRAMS:
        folders = places[place]
        words = line.split()
        if words[0].endswith("sensors@1.0-service"):
            words += sorted(p for p in have if re.fullmatch(r"/(odm|vendor)/lib64/(hw/)?com\.qti\.(settings|sensor)[\w.]*\.so", p))
            words += sorted(p for p in have if p.startswith("/vendor/lib64/camera/components/") and p.endswith(".so"))

        def find(name):
            path = name if name.startswith("/") else next((f"{d}/{name}" for d in folders if f"{d}/{name}" in have), None)
            if path is None or path not in have:
                lost.add(f"{name} (for {words[0].rsplit('/', 1)[-1]})")
                return None
            return real(path)

        todo, seen = {find(w) for w in words} - {None}, set()
        while todo:
            fetch(todo)
            seen |= todo
            todo = {find(n) for p in todo if p in files for n in needed(files[p])} - {None} - seen
        say(f"  {words[0].rsplit('/', 1)[-1]}: {len(seen)} files")
    wanted = set()
    for tree in TREES:
        below = [p for p in have if p.startswith(tree + "/")] or ([tree] if tree in have else [])
        if not below:
            lost.add(tree)
        wanted |= {real(p) for p in below}
    for model in MODELS:
        real(f"/system/etc/{model}")
    fetch(wanted)
    listed = b""
    for path in sorted(have):
        if re.fullmatch(r"/(system|system_ext|vendor|odm)/etc/vintf/(manifest/)?[^/]*\.xml", path) and "matrix" not in path and have[path] is None:
            text = manifest(path, headset.read([path])[path].decode("utf-8", "replace"))
            if "<hal" in text or path.endswith("/vintf/manifest.xml"):
                files[path] = text.encode()
                listed += files[path]
    if UPDATERS.search(listed):
        raise SystemExit("The trimmed service lists still name an updater. Nothing was saved.")
    bad = [p for p in [*files, *links] if NEVER.search(p)]
    if bad:
        raise SystemExit(f"Must not be copied: {bad[:5]}")
    if client and client in files and files[client].count(RIPC_WAIT) == 1:
        files[client] = files[client].replace(RIPC_WAIT, RIPC_SHORT)
        notes = ["the wait for a missing program: 10 s shortened to 0.128 s"]
    else:
        notes = ["the wait for a missing program: this version differs, left at 10 s"]
    engine = next(p for p in files if p.endswith("/libtrackingengines.so"))
    found = priority_check(files[engine])
    if found is None:
        notes.append("the engine's thread priority check: not found in this version, left as it is")
    else:
        at, word = found
        files[engine] = files[engine][:at] + word.to_bytes(4, "little") + files[engine][at + 4:]
        notes.append(f"the engine's thread priority check: at {at:#x}, no longer fatal in the copy")
    paths = "".join(f"{n}={':'.join(d)}\n" for n, d in (("SYSTEM", SYSTEM), ("FIDELITY", FIDELITY), ("VENDOR", vendor), ("TRACKER", TRACKER)))
    files["/q2/paths"] = paths.encode()
    out = {"meta" + p: d for p, d in files.items()}
    out.update({"meta" + p: t for p, t in links.items()})
    firmware = [p.strip() for p in headset.shell("ls /vendor/firmware").split() if FIRMWARE.match(p.strip())]
    out.update({"firmware/" + p.rsplit("/", 1)[1]: d for p, d in headset.read([f"/vendor/firmware/{n}" for n in firmware]).items()})
    for name in ("cdsp.mdt", "CAMERA_ICP.mdt", "evass.mdt"):
        if f"firmware/{name}" not in out:
            lost.add(f"/vendor/firmware/{name}")
    base = next((b for b in ("/persist", "/mnt/vendor/persist") if headset.sizes([f"{b}/calibration/camera_calibration.json"])), "/persist")
    calibration = headset.read([f"{base}/{n}" for n in CALIBRATION])
    out.update({"persist/" + p[len(base) + 1:]: d for p, d in calibration.items()})
    lost |= {f"/persist/{n}" for n in CALIBRATION[:2] if f"{base}/{n}" not in calibration}
    if sum(len(d) for d in out.values()) > LIMIT:
        raise SystemExit("The tracking files are larger than expected. Nothing was saved.")
    report = notes + [f"not on this headset: {n}" for n in sorted(lost)] + [f"left out on purpose: {n}" for n in sorted(left_out)]
    for name in notes:
        say(f"  {name}")
    say(f"  {len(calibration)} calibration files, {len(firmware)} firmware parts for the cameras and the tracking processor")
    return out, report


def archive(found, stream):
    with tarfile.open(fileobj=stream, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for name in sorted(found):
            item = tarfile.TarInfo(name)
            if isinstance(found[name], str):
                item.type, item.linkname = tarfile.SYMTYPE, found[name]
                tar.addfile(item)
                continue
            item.size = len(found[name])
            item.mode = 0o755 if re.search(r"/bin/|\.so$|linker64$", name) else 0o644
            tar.addfile(item, io.BytesIO(found[name]))


def save(adb, serial):
    print("Copying Meta's tracking program and its files. This takes a few minutes ...")
    begun = time.time()
    found, report = collect(Headset(adb, serial))
    OUT.parent.mkdir(exist_ok=True)
    new = OUT.with_suffix(".new")
    with open(new, "wb") as f:
        archive(found, f)
    new.replace(OUT)
    digest = hashlib.sha256()
    with open(OUT, "rb") as f:
        while piece := f.read(1 << 20):
            digest.update(piece)
    sizes = [f"{len(d) if isinstance(d, bytes) else '-> ' + d:>10} {n}" for n, d in sorted(found.items())]
    OUT.with_suffix(".txt").write_text(redact("\n".join([*report, "", *sizes]) + "\n"), encoding="utf-8")
    print(f"Tracking: {len(found)} files, {OUT.stat().st_size >> 20} MiB, {digest.hexdigest()[:12]}, {time.time() - begun:.0f} s")


if __name__ == "__main__":
    tool = find_tool("adb")
    if len(sys.argv) != 2 or not tool:
        sys.exit("usage: tracking.py <serial>, with adb installed")
    save(tool, sys.argv[1])
