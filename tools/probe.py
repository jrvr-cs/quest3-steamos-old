import sys

from common import fastboot, fastboot_devices, find_tool, getvar, new_log, redact, run

ADB = {
    "getprop.txt": "getprop",
    "kernel.txt": "uname -a; cat /proc/version",
    "modules.txt": "cat /proc/modules",
    "cpu.txt": "cat /proc/cpuinfo; ls /sys/devices/system/cpu/cpufreq",
    "memory.txt": "cat /proc/meminfo; df -h",
    "partitions.txt": "ls -l /dev/block/by-name; ls -l /dev/block/bootdevice/by-name",
    "board.txt": "cat /proc/device-tree/model; echo; cat /proc/device-tree/compatible | tr '\\0' ' '",
    "display.txt": "dumpsys SurfaceFlinger --display-id; dumpsys display | grep -iE 'mode|fps|width' | head -n 80",
    "drm.txt": "ls -l /sys/class/drm; for f in /sys/class/drm/card*-*/modes /sys/class/drm/card*-*/status; do echo == $f; cat $f; done",
    "vendor_modules.txt": "ls /vendor/lib/modules /vendor_dlkm/lib/modules /lib/modules",
    "firmware.txt": "ls /vendor/firmware /odm/firmware /vendor/firmware_mnt/image",
    "sensors.txt": "ls /sys/class/leds /sys/class/power_supply /sys/class/thermal /sys/class/udc /sys/class/pwm-tach-fan",
    "battery.txt": "dumpsys battery",
    "root.txt": "id; which su; getenforce",
}


def main():
    log = new_log("probe")
    summary = []

    def say(text):
        print(text, flush=True)
        summary.append(text)

    adb, fb = find_tool("adb"), find_tool("fastboot")
    say(f"adb: {adb or 'NOT FOUND'}")
    say(f"fastboot: {fb or 'NOT FOUND'}")
    seen = False
    if adb:
        _, text = run([adb, "devices"])
        lines = [x.split() for x in text.splitlines()[1:] if x.strip()]
        for state in [x[1] for x in lines if len(x) > 1 and x[1] != "device"]:
            say(f"adb device in state '{state}'" + (": accept the prompt inside the headset" if state == "unauthorized" else ""))
        ready = [x[0] for x in lines if len(x) > 1 and x[1] == "device"]
        if len(ready) == 1:
            seen = True
            for name, command in ADB.items():
                _, text = run([adb, "-s", ready[0], "shell", command], 60)
                (log / name).write_text(redact(text), encoding="utf-8")
            code, text = run([adb, "-s", ready[0], "pull", "/proc/config.gz", str(log / "config.gz")], 60)
            say(f"adb: read {len(ADB)} reports, kernel config {'saved' if code == 0 else 'not readable'}")
        elif ready:
            say(f"adb sees {len(ready)} devices; unplug all but the Quest 3")
    if fb:
        devices = fastboot_devices(fb)
        if len(devices) == 1:
            seen = True
            _, text = fastboot(fb, "getvar", "all", timeout=60, serial=devices[0])
            (log / "fastboot.txt").write_text(redact(text), encoding="utf-8")
            for key in ("product", "unlocked", "current-slot"):
                say(f"fastboot {key}: {getvar(fb, key, devices[0])}")
        elif devices:
            say(f"fastboot sees {len(devices)} devices; unplug all but the Quest 3")
    if not seen:
        say("No headset answered in adb or fastboot mode.")
    (log / "summary.txt").write_text("\n".join(summary) + "\n", encoding="utf-8")
    print(f"\nSaved in {log}")
    return 0 if seen else 1


if __name__ == "__main__":
    sys.exit(main())
