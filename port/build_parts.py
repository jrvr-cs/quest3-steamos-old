import argparse
import gzip
import os
import re
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
LIMIT = 24_000_000
NEVER = {"ufs_qcom.ko", "ufshcd-crypto-qti.ko", "pdfu_initiator.ko", "sensorlock.ko"}
QUEST3_LATE = set("""slimbus.ko bq27xxx_battery.ko bq27xxx_battery_i2c.ko qti_cpufreq_cdev.ko qti_devfreq_cdev.ko qti_qmi_cdev.ko
qti_userspace_cdev.ko cfg80211.ko pci-msm-drv.ko mhi.ko mhi_dev_dtr.ko mhi_dev_uci.ko qrtr-mhi.ko cnss_utils.ko cnss_plat_ipc_qmi_svc.ko
cnss_nl.ko cnss_prealloc.ko wlan_firmware_service.ko memory_dump_v2.ko cnss2.ko btpower.ko bt_fm_slim.ko wlan.ko virtual_sensor.ko""".split())
LEFT_OUT = set("""ufs_qcom ufshcd_crypto_qti qcom_spss spcom spss_utils pdfu_initiator sensorlock llcc_perfmon usb_f_ccid usb_f_cdev
usb_f_diag usb_f_gsi usb_f_qdss dcc_v2 core_hang_detect qcom_soc_wdt gh_virt_wdt""".split())


def retitle(data):
    if b"\0" in data:
        return data
    data = data.replace(b"hostname quest3s", b"hostname quest3")
    return re.sub(rb"Quest(-| )?3S", lambda m: b"Quest" + (m[1] or b"") + b"3", data)


def write_parts(folder, name, blob):
    for old in folder.glob(name + ".*"):
        old.unlink()
    for n, at in enumerate(range(0, len(blob), LIMIT)):
        (folder / f"{name}.{n:02d}").write_bytes(blob[at:at + LIMIT])


def archive(pack, files):
    body = b"".join(pack.newc(n, d, m, 0x7001 + i) for i, (n, (d, m)) in enumerate(files.items()))
    return gzip.compress(body + pack.newc("TRAILER!!!", b"", 0, 0), 9, mtime=0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--upstream", required=True, type=Path)
    ap.add_argument("--kernel", required=True)
    ap.add_argument("--modules", required=True)
    ap.add_argument("--programs", required=True, type=Path)
    a = ap.parse_args()
    sys.path.insert(0, str(a.upstream / "quest3s"))
    import pack_ramtest as pack

    kernel, drivers = pack.built(a.kernel, a.modules)
    base = (a.upstream / "boot_steamos_usb.img").read_bytes()
    alpine, port = pack.alpine(base)
    program = lambda n: (a.programs / n).read_bytes()
    text = lambda p: p.read_bytes().replace(b"\r\n", b"\n")
    late = text(a.upstream / "quest3s" / "modules.load.late").decode().split()
    have = {os.path.basename(n) for n, _, _ in drivers}
    lost = [m for m in late if m not in have]
    print("late drivers this kernel does not have:", " ".join(lost) or "none")

    console = {
        "init": (retitle(text(a.upstream / "quest3s" / "init-ramtest")), 0o100755),
        "etc/quest3": (b"", 0o100644),
        "bin/q3report": (text(PROJECT / "port" / "q3report"), 0o100755),
        "bin/q3serve": (program("q3serve"), 0o100755),
        "bin/qscreen": (program("qscreen"), 0o100755),
        "usr/bin/qscreen": (program("qscreen"), 0o100755),
    }
    wanted = text(a.upstream / "config" / "quest3s-modules.txt").decode().split()
    named = {n.removesuffix(".ko").replace("-", "_"): n for n in have}
    early = [named[w] for w in wanted if w in named and named[w] not in late and w not in LEFT_OUT]
    console["etc/quest3-modules"] = (("\n".join(early) + "\n").encode(), 0o100644)
    console.update({n: (d, m) for n, d, m in drivers if os.path.basename(n) not in NEVER})
    system = {n: (retitle(d), m) for n, d, m in pack.tools(port)}
    for n, d, m in pack.steamos(a.programs / "q3nbd"):
        system[n] = (d if n.endswith("modules.load.late") else retitle(d), m)
    keep = [m for m in late if m in have and m in QUEST3_LATE]
    keep.insert(keep.index("cnss_utils.ko"), "sgm62110-regulator.ko")
    system["lib/modules/modules.load.late"] = (("\n".join(keep) + "\n").encode(), 0o100644)
    system.pop("usr/bin/qscreen", None)

    folder = PROJECT / "parts"
    for name, blob in (("kernel.gz", gzip.compress(kernel, 9, mtime=0)), ("alpine.gz", alpine),
                       ("console.gz", archive(pack, console)), ("steamos.gz", archive(pack, system))):
        write_parts(folder, name, blob)
        print(f"{name}: {len(blob)} bytes")


if __name__ == "__main__":
    main()
