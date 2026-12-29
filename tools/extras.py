import hashlib
import io
import re
import struct
import subprocess
import sys
import tarfile

from common import ROOT, find_tool, redact, run

OUT = ROOT / "extras" / "extras.tar"
LIBRARIES = ("/vendor/lib64", "/odm/lib64", "/apex/com.android.vndk.v34/lib64", "/system/lib64", "/apex/com.android.runtime/lib64/bionic", "/system_ext/lib64")
PLACES = {"/vendor/lib64": "vendor/lib64", "/odm/lib64": "vendor/lib64"}
PROGRAMS = ("/vendor/bin/pd-mapper", "/vendor/bin/audioadsprpcd")
OPTIONAL_PROGRAMS = ("/system/bin/tinymix", "/vendor/bin/tinymix")
WANTED_LIBRARIES = ("libagm.so",)
OPTIONAL_LIBRARIES = ("libadsp_default_listener.so", "libadsprpc.so", "libdl_android.so")
LINKERS = ("/system/bin/linker64", "/apex/com.android.runtime/bin/linker64")
TREES = ("/vendor/dsp/adsp", "/vendor/lib/rfsa/adsp", "/vendor/etc/acdbdata", "/vendor/etc/audio")
SETTINGS = r"^/vendor/etc/[^/]*(resourcemanager|mixer_paths|card-defs|[kK]vManager|backend_conf|audio)[^/]*\.(xml|conf|txt)$|^/vendor/etc/(passwd|group)$"
DSP = r"^(adsp\.(mdt|b\d\d)|adsp[a-z]+\.jsn|battmgr\.jsn)$"
LOADS_OTHERS = re.compile(r"agm|adsp|rpc|libar[-_]|libats|acdb|osal|gsl|gpr|spf|mcs")
NEVER = re.compile(r"(?i)syncboss[^/]*\.bin|unwind-|_archive|pdfu|coulee|flashswap|fwupdate|\.mbn$|\.apex$|qsee|smcinvoke|trusted|sensorlock|keystore|keymint|keymaster|gatekeeper|attest|/persist/")
LIMIT = 200_000_000


def needed(data):
    if data[:5] != b"\x7fELF\x02":
        return []
    start, size, count = struct.unpack_from("<Q", data, 32)[0], *struct.unpack_from("<HH", data, 54)
    loads, dynamic = [], None
    for n in range(count):
        kind, _, offset, address, _, length = struct.unpack_from("<IIQQQQ", data, start + n * size)
        if kind == 1:
            loads.append((address, offset, length))
        elif kind == 2:
            dynamic = offset, length
    if not dynamic:
        return []
    entries = [struct.unpack_from("<QQ", data, at) for at in range(dynamic[0], dynamic[0] + dynamic[1], 16)]
    strings = next((value for tag, value in entries if tag == 5), None)
    if strings is None:
        return []
    base = next(offset + strings - address for address, offset, length in loads if address <= strings < address + length)
    names = []
    for tag, value in entries:
        if tag == 0:
            break
        if tag == 1:
            at = base + value
            names.append(data[at:data.index(b"\0", at)].decode())
    return names


def mentioned(data):
    return sorted({m.decode() for m in re.findall(rb"(?<![\w.+@/-])(?:/vendor/lib64/)?(lib[\w.+@-]{1,80}\.so)(?=\0)", data)})


class Headset:
    def __init__(self, adb, serial):
        self.command = [adb, "-s", serial]

    def shell(self, command):
        return run([*self.command, "shell", command], 90)[1]

    def files(self, place, depth=9):
        lines = self.shell(f"find -L {place} -maxdepth {depth} -type f 2>/dev/null").splitlines()
        return [x.strip() for x in lines if re.fullmatch(r"/[\w./@+,=-]+", x.strip())]

    def read(self, path):
        assert re.fullmatch(r"/[\w./@+,=-]+", path) and ".." not in path, path
        done = subprocess.run([*self.command, "exec-out", f"cat {path}"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120)
        size = self.shell(f"stat -L -c %s {path}").strip()
        if not size.isdigit() or int(size) != len(done.stdout):
            raise OSError(f"{path} was not read completely")
        return done.stdout


def collect(headset, say=print):
    listed = {folder: {p.rsplit("/", 1)[1] for p in headset.files(folder, 1)} for folder in LIBRARIES}
    found, taken = {}, set()

    def add(name, data):
        if NEVER.search("/" + name):
            raise ValueError(f"{name} must not be copied")
        found[name] = data

    def library(name, required, wanted_by):
        if name in taken:
            return []
        folder = next((f for f in LIBRARIES if name in listed[f]), None)
        if not folder:
            if required:
                say(f"  {name} is not on this headset (wanted by {wanted_by})")
            return []
        taken.add(name)
        data = headset.read(f"{folder}/{name}")
        add(f"android/{PLACES.get(folder, 'system/lib64')}/{name}", data)
        return follow(name, data)

    def follow(name, data):
        more = [(n, True, name) for n in needed(data)]
        if LOADS_OTHERS.search(name):
            more += [(n, False, name) for n in mentioned(data) if n in listed["/vendor/lib64"] or n in listed["/odm/lib64"]]
        return more

    todo = [(n, True, "sound") for n in WANTED_LIBRARIES] + [(n, False, "sound") for n in OPTIONAL_LIBRARIES]
    present = set(headset.shell("ls -d " + " ".join(PROGRAMS + OPTIONAL_PROGRAMS + LINKERS) + " 2>/dev/null").split())
    lost = [p for p in PROGRAMS if p not in present]
    if lost or "libagm.so" not in listed["/vendor/lib64"]:
        raise SystemExit("This Quest OS version lacks " + ", ".join(lost or ["libagm.so"]) + ": sound and charging cannot be set up.")
    for path in PROGRAMS + tuple(p for p in OPTIONAL_PROGRAMS if p in present)[:1]:
        data = headset.read(path)
        add("android" + path, data)
        todo += follow(path, data)
    add("android/system/bin/linker64", headset.read(next(p for p in LINKERS if p in present)))
    while todo:
        todo += library(*todo.pop(0))
    say(f"  {len(taken)} libraries")
    for tree in TREES:
        for path in headset.files(tree):
            if not NEVER.search(path):
                add("android" + path, headset.read(path))
    for path in headset.files("/vendor/etc", 1):
        if re.search(SETTINGS, path) and not NEVER.search(path):
            add("android" + path, headset.read(path))
    for path in headset.files("/vendor/etc /odm/etc"):
        if re.search(r"\.(acdb|qwsp|acdbdelta)$", path) and "android" + path not in found:
            add("android" + path, headset.read(path))
    dsp = [p for p in headset.files("/vendor/firmware", 1) if re.match(DSP, p.rsplit("/", 1)[1])]
    if not any(p.endswith("/adsp.mdt") for p in dsp):
        raise SystemExit("/vendor/firmware/adsp.mdt is not readable: sound and charging cannot be set up.")
    for path in dsp:
        add("firmware/" + path.rsplit("/", 1)[1], headset.read(path))
    total = sum(map(len, found.values()))
    if total > LIMIT:
        raise SystemExit(f"{total >> 20} MiB is more than expected. Nothing was saved.")
    return found


def archive(found):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name in sorted(found):
            item = tarfile.TarInfo(name)
            item.size = len(found[name])
            item.mode = 0o755 if re.search(r"/bin/|\.so$", name) else 0o644
            tar.addfile(item, io.BytesIO(found[name]))
    return out.getvalue()


def mounting(headset):
    for place in ("/persist/calibration", "/mnt/vendor/persist/calibration"):
        try:
            text = headset.read(f"{place}/imu_calibration.json").decode("utf-8", "replace")
        except (OSError, subprocess.TimeoutExpired):
            continue
        (OUT.parent / "imu_calibration.json").write_text(redact(text), encoding="utf-8")
        print("Motion sensor calibration: saved")
        return
    print("Motion sensor calibration: not readable")


def save(adb, serial):
    print("Copying the files for charging and sound. This takes a few minutes ...")
    headset = Headset(adb, serial)
    found = collect(headset)
    data = archive(found)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_bytes(data)
    OUT.with_suffix(".txt").write_text("".join(f"{len(found[n]):>10} {n}\n" for n in sorted(found)), encoding="utf-8")
    print(f"Charging and sound: {len(found)} files, {len(data) >> 20} MiB, {hashlib.sha256(data).hexdigest()[:12]}")
    mounting(headset)


if __name__ == "__main__":
    tool = find_tool("adb")
    if len(sys.argv) != 2 or not tool:
        sys.exit("usage: extras.py <serial>, with adb installed")
    save(tool, sys.argv[1])
