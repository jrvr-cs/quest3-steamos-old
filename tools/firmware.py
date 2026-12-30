import subprocess
import sys

import extras
import tracking
from common import ROOT, find_tool, run

FOLDERS = ("/vendor/firmware", "/odm/firmware")
WANTED = ("a740v3_", "gmu_gen70200", "gen70200_")
RADIO = (("/vendor/firmware", "qca6490", ""), ("/vendor/firmware", "wlan", ""), ("/vendor/bt_firmware/image", ".", "qca"), ("/vendor/firmware", "qca", ""))
SKIP = ("wlan_mac.bin",)
REQUIRED = ("a740v3_sqe.fw", "gmu_gen70200.bin")


def main():
    adb = find_tool("adb")
    if not adb:
        sys.exit("adb was not found")
    _, text = run([adb, "devices"])
    ready = [x.split()[0] for x in text.splitlines()[1:] if x.strip().endswith("device")]
    if len(ready) != 1:
        sys.exit("Start the Quest 3 normally into Quest OS, connect only that headset and accept USB debugging.")
    shell = lambda command: run([adb, "-s", ready[0], "shell", command], 60)[1]
    if shell("getprop ro.product.device").strip() != "eureka":
        sys.exit("This headset is not a Quest 3 (eureka).")
    out = ROOT / "firmware"
    out.mkdir(exist_ok=True)
    got = []
    for folder in FOLDERS:
        for name in shell(f"ls {folder}").split():
            if name.startswith(WANTED) and "/" not in name:
                code, message = run([adb, "-s", ready[0], "pull", f"{folder}/{name}", str(out / name)], 60)
                print(name if code == 0 else f"{name}: {message.strip()}")
                if code == 0:
                    got.append(name)
    radio = 0
    for base, folder, target in RADIO:
        for line in shell(f"cd {base} 2>/dev/null && find -L {folder} -type f 2>/dev/null").splitlines():
            name = line.strip().removeprefix("./")
            parts = name.split("/")
            if not name or ".." in parts or parts[-1] in SKIP or (target and not name.endswith((".tlv", ".bin"))):
                continue
            place = out.joinpath(*([target] if target else []), *parts)
            place.parent.mkdir(parents=True, exist_ok=True)
            code, message = run([adb, "-s", ready[0], "pull", f"{base}/{name}", str(place)], 60)
            if code:
                print(f"{name}: {message.strip()}")
            else:
                radio += 1
    print(f"Wi-Fi and Bluetooth: {radio} files")
    missing = [n for n in REQUIRED if n not in got]
    if missing:
        sys.exit(f"Not readable on this headset: {', '.join(missing)}")
    extras.save(adb, ready[0])
    try:
        tracking.save(adb, ready[0])
    except (OSError, ValueError, StopIteration, subprocess.TimeoutExpired) as e:
        print(f"Position tracking: its files could not be copied ({e!r}). Everything else is complete.")
    print(f"{len(got) + radio} files copied. They belong to Qualcomm and Meta: do not share the folders firmware and extras.")


if __name__ == "__main__":
    main()
