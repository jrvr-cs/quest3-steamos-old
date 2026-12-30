import argparse
import gzip
import os
import re
import sys
import tarfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
BASE = PROJECT / "base"
LIMIT = 24_000_000
NEVER = {"ntsync.ko", "ufs_qcom.ko", "ufshcd-crypto-qti.ko", "pdfu_initiator.ko", "sensorlock.ko"}
QUEST3_LATE = set("""slimbus.ko bq27xxx_battery.ko bq27xxx_battery_i2c.ko qti_cpufreq_cdev.ko qti_devfreq_cdev.ko qti_qmi_cdev.ko
qti_userspace_cdev.ko cfg80211.ko pci-msm-drv.ko mhi.ko mhi_dev_dtr.ko mhi_dev_uci.ko qrtr-mhi.ko cnss_utils.ko cnss_plat_ipc_qmi_svc.ko
cnss_nl.ko cnss_prealloc.ko wlan_firmware_service.ko memory_dump_v2.ko cnss2.ko btpower.ko bt_fm_slim.ko wlan.ko virtual_sensor.ko""".split())
# ADSP service discovery uses the IPCRTR GLINK channel (qrtr-smd).
EXTRA = """qrtr-smd.ko pinctrl_lpi_dlkm.ko swr_dlkm.ko swr_ctrl_dlkm.ko wcd_core_dlkm.ko audio_prm_dlkm.ko wcd9xxx_dlkm.ko mbhc_dlkm.ko stub_dlkm.ko
wcd938x_dlkm.ko swr_dmic_dlkm.ko swr_haptics_dlkm.ko hdmi_dlkm.ko wcd937x_dlkm.ko wcd937x_slave_dlkm.ko wcd938x_slave_dlkm.ko
wsa883x_dlkm.ko lpass_cdc_dlkm.ko lpass_cdc_rx_macro_dlkm.ko lpass_cdc_tx_macro_dlkm.ko lpass_cdc_va_macro_dlkm.ko
lpass_cdc_wsa_macro_dlkm.ko lpass_cdc_wsa2_macro_dlkm.ko audpkt_ion_dlkm.ko audio_pkt_dlkm.ko snd-soc-max98388.ko snd-soc-ak4333.ko
snd-usb-audio-qmi.ko bam_dma.ko slim-qcom-ngd-ctrl.ko machine_dlkm.ko miscfifo.ko dmabuf_reorder.ko powerstate_mgr.ko syncboss_miscfifo.ko
syncboss_powerstate.ko syncboss_direct_channel.ko syncboss_timesync.ko syncboss_spi.ko meta_swd.ko""".split()
TRACKING = "camcc-anorak.ko videocc-anorak.ko cdsp-loader.ko qsee_ipc_irq_bridge.ko ipclite.ko synx-driver-v2.ko msm-eva.ko camera.ko".split()
LEFT_OUT = set("""ufs_qcom ufshcd_crypto_qti qcom_spss spcom spss_utils pdfu_initiator sensorlock llcc_perfmon usb_f_ccid usb_f_cdev
usb_f_diag usb_f_gsi usb_f_qdss dcc_v2 core_hang_detect qcom_soc_wdt gh_virt_wdt""".split())


def retitle(data):
    if b"\0" in data:
        return data
    data = data.replace(b"hostname quest3s", b"hostname quest3")
    return re.sub(rb"Quest(-| )?3S", lambda m: b"Quest" + (m[1] or b"") + b"3", data)


def quest3_names(data):
    new = b"Quest 3 SteamOS"
    old = b"Quest 3S SteamOS"
    return data.replace(old + b"\0", new + b"\0\0") if old + b"\0" in data else data


def write_parts(folder, name, blob):
    for old in folder.glob(name + ".*"):
        old.unlink()
    for n, at in enumerate(range(0, len(blob), LIMIT)):
        (folder / f"{name}.{n:02d}").write_bytes(blob[at:at + LIMIT])


def archive(pack, files):
    order = sorted(files.items(), key=lambda f: not f[1][1] & 0o40000 or f[1][1] & 0o100000)
    body = b"".join(pack.newc(n, d, m, 0x7001 + i) for i, (n, (d, m)) in enumerate(order))
    return gzip.compress(body + pack.newc("TRAILER!!!", b"", 0, 0), 9, mtime=0)


def start_tools(pack):
    with tarfile.open(BASE / "start" / "port-tools.tar.gz") as tools:
        files = [(i.name, tools.extractfile(i).read() if i.isfile() else b"", (0o40000 if i.isdir() else 0o100000) | i.mode) for i in tools]
    return gzip.compress(b"".join(pack.newc(n, d, m, 1 + i) for i, (n, d, m) in enumerate(files)) + pack.newc("TRAILER!!!", b"", 0, 0), 1, mtime=0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kernel", required=True)
    ap.add_argument("--modules", required=True)
    ap.add_argument("--programs", required=True, type=Path)
    a = ap.parse_args()
    sys.path.insert(0, str(BASE / "quest3s"))
    import pack_ramtest as pack

    kernel, drivers = pack.built(a.kernel, a.modules)
    alpine = (BASE / "start" / "alpine.cpio.gz").read_bytes()
    program = lambda n: (a.programs / n).read_bytes()
    text = lambda p: p.read_bytes().replace(b"\r\n", b"\n")
    late = text(BASE / "quest3s" / "modules.load.late").decode().split()
    have = {os.path.basename(n) for n, _, _ in drivers}
    lost = [m for m in late if m not in have]
    print("late drivers this kernel does not have:", " ".join(lost) or "none")

    console = {
        "init": (retitle(text(BASE / "quest3s" / "init-ramtest")), 0o100755),
        "etc/quest3": (b"", 0o100644),
        "bin/q3report": (text(PROJECT / "port" / "q3report"), 0o100755),
        "bin/q3serve": (program("q3serve"), 0o100755),
        "bin/qscreen": (program("qscreen"), 0o100755),
        "usr/bin/qscreen": (program("qscreen"), 0o100755),
    }
    wanted = text(BASE / "config" / "quest3s-modules.txt").decode().split()
    named = {n.removesuffix(".ko").replace("-", "_"): n for n in have}
    early = [named[w] for w in wanted if w in named and named[w] not in late and w not in LEFT_OUT]
    console["etc/quest3-modules"] = (("\n".join(early) + "\n").encode(), 0o100644)
    console.update({n: (d, m) for n, d, m in drivers if os.path.basename(n) not in NEVER})
    system = {n: (retitle(d), m) for n, d, m in pack.tools(start_tools(pack))}
    for n, d, m in pack.steamos(a.programs / "q3nbd"):
        system[n] = (d if n.endswith("modules.load.late") else retitle(d), m)
    release = re.search(rb"Linux version (\S+)", kernel)[1].decode()
    waits = [d for n, d, _ in drivers if n.endswith("/ntsync.ko")]
    if not waits:
        sys.exit("ntsync.ko is missing: kernel/ntsync has to be built with the kernel")
    system[f"usr/share/q3svr/ntsync-{release}.ko"] = (waits[0], 0o100644)
    keep = [m for m in late if m in have and m in QUEST3_LATE]
    keep.insert(keep.index("cnss_utils.ko"), "sgm62110-regulator.ko")
    gone = [m for m in EXTRA if m not in have]
    if gone:
        sys.exit("this kernel lacks: " + " ".join(gone))
    keep += EXTRA
    system["etc/quest3-extra-modules"] = (("\n".join(EXTRA) + "\n").encode(), 0o100644)
    for name, own in (("usr/share/q3svr/driver_q2hmd.so", pack.driver(program("driver_q2hmd.so"))), ("usr/share/q3svr/libq2vrdisplay.so", program("libq2vrdisplay.so"))):
        if name not in system:
            sys.exit(f"{name} is not where it was")
        system[name] = (quest3_names(own), 0o100644)
    island = BASE / "image" / "src" / "island"
    for name, data in (("island-inner.sh", retitle(text(BASE / "quest3s" / "island-inner.sh"))), ("q2logd.py", text(island / "q2logd.py")),
                       ("q2ctlinput.py", text(island / "q2ctlinput.py")), ("q2metapose", program("q2metapose")), ("q2/libq2island.so", program("libq2island.so")),
                       ("q2/q2islandhost", program("q2islandhost")), ("q2/q2haptics", program("q2haptics")), ("q2/q3eyes", program("q3eyes")),
                       ("q3eyesmap", text(PROJECT / "port" / "q3eyesmap")), ("q3look", text(PROJECT / "port" / "q3look")), ("q3look.py", text(PROJECT / "port" / "q3look")), ("q3check", text(PROJECT / "port" / "q3check")), ("q3level", text(PROJECT / "port" / "q3level")), ("q3hold", text(PROJECT / "port" / "q3hold"))):
        system[f"etc/q3tracker/{name}"] = (data, 0o100755)
    system["etc/q3tracker"] = system["etc/q3tracker/q2"] = (b"", 0o40755)
    lost = [m for m in TRACKING if m not in have]
    if lost:
        sys.exit("this kernel lacks: " + " ".join(lost))
    for name in ("q3extras", "q3headcal", "q3tracking", "q3room", "q3view", "q3memory", "q3ahead"):
        system[f"etc/{name}"] = (text(PROJECT / "port" / name), 0o100755)
    system["etc/q3loading"] = (text(PROJECT / "port" / "q3loading"), 0o100755)
    system["etc/q3movie"] = (text(PROJECT / "port" / "q3movie"), 0o100755)
    system["etc/q3loading.gz"] = ((PROJECT / "port" / "loading.gz").read_bytes(), 0o100644)
    system["etc/q3stone"] = (program("q3stone"), 0o100755)
    system["lib/modules/modules.load.late"] = (("\n".join(keep) + "\n").encode(), 0o100644)
    system.pop("usr/bin/qscreen", None)

    folder = PROJECT / "parts"
    for name, blob in (("kernel.gz", gzip.compress(kernel, 9, mtime=0)), ("alpine.gz", alpine),
                       ("console.gz", archive(pack, console)), ("steamos.gz", archive(pack, system))):
        write_parts(folder, name, blob)
        print(f"{name}: {len(blob)} bytes")


if __name__ == "__main__":
    main()
