#!/usr/bin/env python3
"""Packs the parts of Quest OS that Meta's tracking needs on a Quest 3S. Unpack the result into /opt/q3s/meta on SteamOS's disk.

  python -I quest3s/pack_island.py <extracted firmware folder> <libq2island.so> <q2islandhost> <q3camera> <q2metapose> <out.tar.gz>

The firmware folder has 02_Filesystems/{Partitions,APEX} and 03_Metadata/fs_inventory in it and is only read. Needs pyelftools.
The archive holds Meta's and Qualcomm's files: never put it in git or on a server.

In it: the test itself (island-inner.sh), the programs below, every library they link to (found the way Android's linker finds it),
the ones they load by name, and their settings. The build stops when a program would miss a library or a function, or when a
file of DENY gets in.
"""
import io, json, os, posixpath, re, sys, tarfile

from elftools.elf.elffile import ELFFile

# Where Android's linker looks, in this order. island-inner.sh reads the three lists from /q2/paths.
BIONIC = "/apex/com.android.runtime/lib64/bionic"
SYSTEM = ["/system/lib64", "/system_ext/lib64", BIONIC]
TRACKER = ["/q2/tracklib"] + SYSTEM + ["/odm/lib64", "/vendor/lib64"]
# The tracker asks for libripcsystem.so, which no build has. And /odm's IPC manager works without Android's Java side (240 more libraries).
LINKS = {"/q2/tracklib/libripcsystem.so": "/system_ext/lib64/libripcclient.oculus.so",
         "/q2/tracklib/libripcmanager.oculus.so": "/odm/lib64/libripcmanager.oculus.so"}
FIDELITY = SYSTEM + [f"/apex/com.android.{a}/lib64" for a in ("art", "i18n", "os.statsd")]
VENDOR = ["/odm/lib64", "/vendor/lib64", "/apex/com.android.vndk.v34/lib64", "/odm/lib64/hw", "/vendor/lib64/hw", BIONIC, "/system/lib64"]
# One line per program: itself, then what it loads with dlopen (from its strings, and seen in its code).
PROGRAMS = [(SYSTEM, p) for p in (
    "/system/bin/servicemanager", "/system/bin/hwservicemanager", "/system/bin/dumpsys", "/system/bin/lshal",
    "/system/bin/toolbox",
    "/system/bin/hw/android.system.suspend-service", "/system_ext/bin/hw/vendor.oculus.hardware.telemetry@1.0-service")] + [
    (FIDELITY, "/system_ext/bin/trackingfidelityservice"),   # with Android's big libraries, for its settings
    (TRACKER, "/odm/bin/trackingservice libtrackingengines.so libossdk.oculus.so libripcsystem.so libripcmanager.oculus.so"
              " /odm/lib64/libosndk.libripcmanager.lazy.so libripcclient.oculus.so libhzos_trackingclient.meta.so libhzos_trackingclient_internal.meta.so"
              " libdl_android.so libsynx.so libeva.so libhexagon.so libcdsprpc.so"
              " /vendor/lib64/hw/android.hardware.graphics.mapper@4.0-impl-qti-display.so"),
    (VENDOR, "/vendor/bin/vndservicemanager"),
    (VENDOR, "/vendor/bin/cdsprpcd libcdsp_default_listener.so"),
    (VENDOR, "/vendor/bin/hw/vendor.qti.hardware.display.allocator-service libadreno_utils.so libcamxexternalformatutils.so"),
    (VENDOR, "/odm/bin/hw/vendor.oculus.hardware.sensors@1.0-service libdeviceid.so libxrcameratal.so libxrcamerahal_adapter.so"
             " libxrcamerahal.so libispcontroller.so camera.qcom.so com.qti.settings.halliday.so com.qti.chi.override.so com.qti.chiusecaseselector.so libgipp.so"
             " libipebpsstriping.so libqmcl.so libcamxtintlessalgo.so android.hardware.graphics.mapper@4.0-impl-qti-display.so libadreno_utils.so"
             " libcamxexternalformatutils.so /vendor/lib64/camera/components/*")]
# Settings, models and DSP code. Left out: the hand and body models (130 MB).
MODELS = "input_tracking iot object_tracking scene_objects tkb facetracking".split()   # the tracker opens them below /system/etc, a link to /odm/etc
TREES = """/system/bin/linker64 /system/bin/bootstrap/linker64 /system/bin/getprop /apex/com.android.runtime/bin/linker64
/system/build.prop /system_ext/etc/build.prop /product/etc/build.prop /vendor/build.prop /odm/etc/build.prop
/system/etc/task_profiles.json /system/etc/cgroups.json /vendor/etc/task_profiles.json /system/etc/xrs-hmdconfig.capnp.bin
/system_ext/etc/passwd /system_ext/etc/group /vendor/etc/passwd /vendor/etc/group /odm/etc/passwd /odm/etc/group
/odm/etc/trackingservice.cfg /odm/etc/sensorservice.cfg /odm/etc/thread_priority.cfg /odm/etc/versions_info.txt /odm/etc/build_flags.json
/odm/etc/camera /odm/etc/cameramuxmode /vendor/etc/camera /vendor/etc/peripheralconfig
/vendor/dsp/cdsp /vendor/lib/rfsa/adsp""".split() + [f"/odm/etc/{m}" for m in MODELS]
# Never in the archive: firmware images and the programs that write them, and everything with keys or TrustZone.
# (libqmcl.so is not one of them: it is Meta's exposure and white balance. Without it, or without libcamxtintlessalgo.so, the colour cameras end the sensors service.)
DENY = re.compile(r"(?i)/firmware/|syncboss[^/]*\.bin|unwind-|-unwind|_archive|-archive|pdfu|caldera|coulee|jedi|hotplugd|fw_init|board_init"
                  r"|flashswap|vrsensorsctl|fwupdate|fwmgmt|maintenanceboot-service|charging_accessory|\.mbn$|\.tlv$|\.apex$|qsee|smcinvoke|trusted"
                  r"|sensorlock(?!-V\d-ndk\.so$)|keystore|keymint|keymaster|keybox|gatekeeper|attest|devicecert|/persist/")
# The HALs that run here. A lookup of a listed one that does not run waits for ever, and nobody may find an updater.
KEEP = ("android.hidl.", "android.system.suspend", "android.hardware.sensors", "vendor.oculus.hardware.sensors",
        "vendor.oculus.hardware.telemetry", "android.hardware.graphics.allocator", "android.hardware.graphics.mapper",
        "vendor.qti.hardware.display.allocator", "vendor.qti.hardware.display.mapper")
KEEP_ODM = ("oculus.internal", "horizonos.perception.", "vendor.meta.parfait")   # served by the tracker and the sensors service

# While it starts, the tracker asks three times for a Meta program that does not run here and waits 10 s each time; the head stays
# frozen that long. 128 ms do: "x28 = x20 (10000) * 1000000 ns" becomes "x28 = 1000000 ns << 7".
RIPC, WAIT, SHORT = "/lib64/libripcclient.oculus.so", bytes.fromhex("9c7e089b"), bytes.fromhex("1ce179d3")

APEXES = [("system__system_apex_com.android.runtime.apex", "system_system_apex_com.android.runtime.apex", "com.android.runtime"),
          ("vendor__apex_com.android.vndk.current.on_vendor.apex", "vendor_apex_com.android.vndk.current.on_vendor.apex", "com.android.vndk.v34"),
          *((f"system__system_apex_com.android.{a}.apex", f"system_system_apex_com.android.{a}.apex", f"com.android.{a}") for a in ("art", "i18n", "os.statsd"))]


def inventory(fw):
    """{path on the headset: (type, mode, file on this PC, link target)}"""
    fs = {}
    def add(name, host, prefix, only=""):
        with open(f"{fw}/03_Metadata/fs_inventory/{name}.json", encoding="utf-8") as f:
            for e in json.load(f)["entries"]:
                if e["path"].startswith(only):
                    fs[(prefix + e["path"]).rstrip("/")] = (e["type"], e["mode"] & 0o777, f"{fw}/02_Filesystems/{host}/{e['disk_path']}", e.get("target"))
    add("system", "Partitions/system", "", "/system/")
    for p in ("system_ext", "vendor", "odm", "product"):
        add(p, "Partitions/" + p, "/" + p)
    for name, host, apex in APEXES:
        add("apex_" + name, f"APEX/{host}/payload", "/apex/" + apex)
    fs.update((p, ("symlink", 0o777, None, to)) for p, to in LINKS.items())
    return fs


def main(fw, shim, host, camera, metapose, out):
    fs, files, elfs = inventory(fw), set(), {}

    def take(path):
        """Adds a file and the links that lead to it; returns the file."""
        while fs[path][0] == "symlink":
            files.add(path)
            path = posixpath.normpath(posixpath.join(posixpath.dirname(path), fs[path][3]))
            assert path in fs, f"{path}: link goes nowhere"
        files.add(path)
        return path

    def elf(path):
        if path not in elfs:
            with open(fs[path][2], "rb") as f:
                e = ELFFile(f)
                need = [t.needed for t in e.get_section_by_name(".dynamic").iter_tags("DT_NEEDED")]
                syms = [(s.name, s["st_shndx"] == "SHN_UNDEF", s["st_info"]["bind"]) for s in e.get_section_by_name(".dynsym").iter_symbols() if s.name]
            elfs[path] = need, {n for n, u, _ in syms if not u}, {n for n, u, b in syms if u and b != "STB_WEAK"}
        return elfs[path]

    for dirs, line in PROGRAMS:
        def find(name):
            hit = name if name in fs else next((f"{d}/{name}" for d in dirs if f"{d}/{name}" in fs), None)
            assert hit, f"{line.split()[0]}: {name} is not in this firmware"
            return hit
        todo, seen = [], set()
        for name in line.split():
            todo += [p for p in fs if posixpath.dirname(p) == name[:-2]] if name.endswith("/*") else [find(name)]
        while todo:
            path = take(todo.pop())
            if path not in seen:
                seen.add(path)
                todo += [find(n) for n in elf(path)[0]]
        have = set().union(*(elf(p)[1] for p in seen))
        lost = {p: sorted(elf(p)[2] - have)[:3] for p in seen if elf(p)[2] - have}
        lost = {p: n for p, n in lost.items() if not all(x.startswith("__cfi") for x in n)}
        assert not lost, f"{line.split()[0]}: functions nobody has: {lost}"
        print(f"  {line.split()[0]}: {len(seen)} files")
    for t in TREES:
        below = [p for p in fs if p.startswith(t + "/") and fs[p][0] != "dir"]
        for p in below or [t]:
            take(p)
    files.update(f"/system/etc/{m}" for m in MODELS)

    data = {}
    for p in fs:   # the manifests, cut down to what runs here
        if re.match(r"/(system|system_ext|vendor|odm)/etc/vintf/(manifest/)?[^/]*\.xml$", p) and "matrix" not in p:
            keep = KEEP + (KEEP_ODM if p.startswith("/odm/") or p.endswith(("/memorybroker_manifest.xml", "/trackingfidelity_manifest.xml")) else ())   # the tracker registers the first one too, or aborts
            text = open(fs[p][2], encoding="utf-8").read()
            text = re.sub(r"<hal\b.*?</hal>\s*", lambda m: m[0] if re.search(r"<name>\s*([^<\s]+)", m[0])[1].startswith(keep) else "", text, flags=re.S)
            if "<hal" in text or p.endswith("/vintf/manifest.xml"):
                data[p] = text.encode()
    listed = b"".join(data.values())
    assert b"ICameraProvider" in listed and b"IDomainPowerGate" in listed and b"ISystemSuspend" in listed and b"IMemoryBrokerService" in listed, "manifests: a HAL that runs here is missing"
    assert not re.search(rb"(?i)hotplug|fwupdate|keystore|keymint|qsee|sensorlock|attest", listed), "manifests: a HAL that must not be found is listed"
    for name, src in (("/q2/libq2island.so", shim), ("/q2/q2islandhost", host), ("/q2/q3camera", camera)):
        data[name] = open(src, "rb").read()
    here = os.path.dirname(os.path.abspath(__file__))
    for name, src in (("/island-inner.sh", "island-inner.sh"), ("/q2logd.py", "../image/src/island/q2logd.py"), ("/q2ctlinput.py", "../image/src/island/q2ctlinput.py")):
        data[name] = open(f"{here}/{src}", "rb").read().replace(b"\r\n", b"\n")
    data["/q2/q2haptics"] = open(f"{here}/../image/prebuilt/island/q2haptics", "rb").read()
    data["/q2metapose"] = open(metapose, "rb").read()
    assert b"/run/q2metarecenter\0" in data["/q2metapose"], f"{metapose}: not the Quest 3S build (-DQ3S)"
    data["/q2/paths"] = "".join(f"{n}={':'.join(d)}\n" for n, d in (("SYSTEM", SYSTEM), ("FIDELITY", FIDELITY), ("VENDOR", VENDOR), ("TRACKER", TRACKER))).encode()
    assert b"Q2ISLAND-BLOCKED-FW" in data["/q2/libq2island.so"] and b"syncboss packet" in data["/q2/libq2island.so"], f"{shim}: not the Quest 3S build (-DQ3S)"
    assert b"\0/system/bin/linker64\0" in data["/q2/q2islandhost"], f"{host}: wrong loader path (Git Bash changes it: set MSYS_NO_PATHCONV=1)"

    bad = [p for p in files | set(data) if DENY.search(p)]
    assert not bad, f"must not be in the archive: {bad}"
    total = 0
    with tarfile.open(out, "w:gz", compresslevel=6) as tar:
        done = set()
        for p in sorted(files | set(data)):
            parts = p.strip("/").split("/")
            for i in range(1, len(parts)):
                d = "/".join(parts[:i])
                if d not in done:
                    done.add(d)
                    ti = tarfile.TarInfo(d)
                    ti.type, ti.mode = tarfile.DIRTYPE, 0o755
                    tar.addfile(ti)
            ti = tarfile.TarInfo(p.strip("/"))
            if p in files and fs[p][0] == "symlink":
                ti.type, ti.linkname, ti.mode = tarfile.SYMTYPE, fs[p][3], 0o777
                tar.addfile(ti)
                continue
            body = data[p] if p in data else open(fs[p][2], "rb").read()
            ti.size, ti.mode = len(body), fs[p][1] if p in fs else 0o755
            if p.endswith(RIPC):
                assert body.count(WAIT) == 1, f"{p}: another build, the 10 s wait is not where it was"
                body = body.replace(WAIT, SHORT)
            total += len(body)
            tar.addfile(ti, io.BytesIO(body))
    print(f"{out}: {len(files | set(data))} files, {total >> 20} MB, {os.path.getsize(out) >> 20} MB packed")


if __name__ == "__main__":
    assert DENY.search("/odm/firmware/syncboss-app.bin") and DENY.search("/odm/bin/hw/hotplugd") and not DENY.search("/odm/lib64/libsyncboss.so")
    if len(sys.argv) != 7:
        sys.exit(__doc__)
    main(*sys.argv[1:])
