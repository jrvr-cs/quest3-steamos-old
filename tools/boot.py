import argparse
import io
import os
import socket
import subprocess
import sys
import tarfile
import time

import make_image
from common import PRODUCT, ROOT, fastboot, fastboot_devices, find_tool, getvar, new_log, redact, run

HEADSET = "fe80::51:33ff:fe53:1"
REPORT_PORT = 10808
LAST_WORDS = "for f in /sys/fs/pstore/*; do [ -f $f ] && echo == $f && cat $f; done; for p in ro.boot.bootreason sys.boot.reason sys.boot.reason.last persist.sys.boot.reason.history; do echo == $p; getprop $p; done; echo == uptime; cat /proc/uptime"


def ask(question):
    return input(question + " [y/N] ").strip().lower() in ("y", "yes")


def wait_for_fastboot(tool, seconds):
    end = time.time() + seconds
    while time.time() < end:
        found = fastboot_devices(tool)
        if found:
            return found
        time.sleep(1)
    return []


def last_words(adb, serial):
    code, text = run([adb, "-s", serial, "shell", LAST_WORDS], 40)
    if code in (124, 127) or not text.strip():
        return None
    log = new_log("last-restart")
    (log / "last-restart.txt").write_text(redact(text), encoding="utf-8")
    kept = "== /sys/fs/pstore/" in text
    print("Saved why the headset last restarted" + (", with its last messages." if kept else ". It kept no messages."))
    return log


def headset_in_fastboot(tool):
    found = fastboot_devices(tool)
    if not found:
        adb = find_tool("adb")
        lines = run([adb, "devices"])[1].splitlines()[1:] if adb else []
        ready = [x.split()[0] for x in lines if x.strip().endswith("device")]
        if len(ready) == 1:
            if not ask("The headset is in Quest OS. Restart it into its bootloader now?"):
                sys.exit("Nothing was done.")
            last_words(adb, ready[0])
            run([adb, "-s", ready[0], "reboot", "bootloader"])
            found = wait_for_fastboot(tool, 60)
    if len(found) != 1:
        sys.exit(f"fastboot sees {len(found)} devices, not one. Hold Volume Down and Power until the boot menu shows, then try again.")
    return found[0]


def verify(tool, serial, size):
    product = getvar(tool, "product", serial)
    if product != PRODUCT:
        sys.exit(f"The bootloader says product '{product}', not '{PRODUCT}'. Nothing was sent.")
    if getvar(tool, "unlocked", serial) != "yes":
        sys.exit("The bootloader does not say 'unlocked: yes'. Nothing was sent.")
    limit = getvar(tool, "max-download-size", serial)
    if limit:
        limit = int(limit, 16 if limit.lower().startswith("0x") else 10)
        if size > limit:
            sys.exit(f"The image has {size} bytes and the bootloader takes {limit}. Nothing was sent.")
    print("Checked: Quest 3, unlocked, image fits.")


def connect(port, seconds):
    end = time.time() + seconds
    while time.time() < end:
        for index, _ in socket.if_nameindex():
            link = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            link.settimeout(0.3)
            try:
                link.connect((HEADSET, port, 0, index))
                link.settimeout(60)
                return link
            except OSError:
                link.close()
        time.sleep(0.5)
    return None


def unpack_report(data, folder):
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for member in archive:
            name = member.name.rsplit("/", 1)[-1]
            if member.isfile() and member.size < 20_000_000:
                text = archive.extractfile(member).read().decode("utf-8", "replace")
                (folder / name).write_text(redact(text), encoding="utf-8")


def console(tool, serial, image, log):
    send(tool, serial, image, log)
    print("Waiting up to 2 minutes for the headset's report over USB ...")
    link = connect(REPORT_PORT, 120)
    if not link:
        (log / "result.txt").write_text("booted, no report over USB\n", encoding="utf-8")
        sys.exit("No answer over USB. Note the LED colour and what the lenses show. Hold Power for 10 seconds to return to Quest OS.")
    save_report(link, log)
    (log / "result.txt").write_text("booted, report received\n", encoding="utf-8")
    print("The Quest 3 is running this kernel from RAM.")
    print("Put it on. The volume buttons change the line marked >: Shift until both eyes see one picture, Tilt until the text is level.")
    print("A SHORT press of the power button switches between the two lines. Holding it for 10 seconds restarts the headset.")
    print("It restarts into Quest OS by itself about 13 minutes after the start.")
    input("Press Enter here when it looks right ... ")
    link = connect(REPORT_PORT, 20)
    if not link:
        sys.exit("The headset does not answer any more. Nothing was saved: run this again.")
    save_report(link, log)
    try:
        shift, tilt = make_image.alignment((log / "eyeshift.txt").read_text())
    except (OSError, ValueError):
        sys.exit("The headset did not say which alignment it uses. Nothing was saved.")
    make_image.LENSES.write_text(f"{shift} {tilt:.1f}\n")
    print(f"Saved: shift {shift}, tilt {tilt:.1f}. SteamOS will use them too.")
    print("Hold Power for 10 seconds to return to Quest OS.")


def save_report(link, log):
    data = bytearray()
    with link:
        while piece := link.recv(65536):
            data += piece
    unpack_report(bytes(data), log)


def send(tool, serial, image, log):
    code, text = fastboot(tool, "boot", str(image), timeout=180, serial=serial)
    (log / "fastboot.txt").write_text(redact(text), encoding="utf-8")
    print(text.strip())
    if code:
        sys.exit("The bootloader did not start the image. Nothing was written to the headset.")


def steamos(tool, serial, image, log):
    disk = ROOT / "steamos" / "disk.img"
    ready = log / "disk-ready"
    server = subprocess.Popen([sys.executable, str(ROOT / "tools" / "q3s_serve.py"), str(disk)], env={**os.environ, "Q3_LOGS": str(log), "Q3_READY": str(ready), "Q3_EXTRAS": str(ROOT / "extras" / "extras.tar"), "Q3_TRACKING": str(ROOT / "extras" / "tracking.tar")})
    try:
        while not ready.exists():
            if server.poll() is not None:
                sys.exit("The disk server did not start. Nothing was sent to the headset.")
            time.sleep(0.2)
        ready.unlink()
        send(tool, serial, image, log)
        print("SteamVR starts by itself. 7-log.bat shows the live log on the PC.")
        print("Keep this window open: SteamOS's disk is on this PC. Unplugging the cable restarts the headset into Quest OS.")
        server.wait()
    except KeyboardInterrupt:
        print("Stopping. The headset restarts into Quest OS.")
    finally:
        if server.poll() is None:
            server.terminate()
            server.wait()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=("console", "steamos"))
    ap.add_argument("--basic", action="store_true", help="leave out charging, sound and head tracking")
    ap.add_argument("--desktop", action="store_true", help="start with the desktop instead of SteamVR")
    ap.add_argument("--log", action="store_true", help="show the text log in the headset during the start instead of the loading picture")
    options = ap.parse_args()
    kind = options.kind
    if kind == "steamos" and not (ROOT / "steamos" / "disk.img").is_file():
        sys.exit("steamos/disk.img is missing. Run 4-get-steamos.bat first.")
    tool = find_tool("fastboot")
    if not tool:
        sys.exit("fastboot was not found")
    if kind == "steamos" and not options.basic and not (ROOT / "extras" / "extras.tar").is_file():
        print("No charging and no sound: run 2-get-firmware.bat again to copy their files from the headset.")
    if kind == "steamos" and not (ROOT / "extras" / "tracking.tar").is_file():
        print("No position tracking: run 2-get-firmware.bat again to copy its files from the headset.")
    image = make_image.build(kind, options.basic, options.desktop, options.log)
    size = make_image.check(image)
    serial = headset_in_fastboot(tool)
    verify(tool, serial, size)
    print("This starts the image from RAM with 'fastboot boot'. Nothing is flashed.")
    if not ask("Start it now?"):
        sys.exit("Nothing was done.")
    {"console": console, "steamos": steamos}[kind](tool, serial, image, new_log(kind))


if __name__ == "__main__":
    main()
