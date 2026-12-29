import os
import re
import shutil
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "logs"
PRODUCT = "eureka"
FASTBOOT_ALLOWED = {"devices", "getvar", "boot"}


def find_tool(name):
    exe = name + (".exe" if os.name == "nt" else "")
    override = os.environ.get(name.upper())
    if override and Path(override).is_file():
        return override
    hit = shutil.which(exe)
    if hit:
        return hit
    home = Path.home()
    places = [
        ROOT / "platform-tools",
        home / "AppData/Local/Android/Sdk/platform-tools",
        home / "Downloads/platform-tools",
        home / "Desktop/platform-tools",
        Path("C:/platform-tools"),
        Path("C:/adb"),
        Path("C:/Android/platform-tools"),
        Path("C:/Program Files/Meta Quest Developer Hub/resources/bin"),
    ]
    places += [p.parent for p in (home / "Downloads").glob("*/platform-tools/" + exe)]
    places += [p.parent for p in (home / "Downloads").glob("*/" + exe)]
    places += [p.parent for p in Path("C:/Program Files/Unity/Hub/Editor").glob(
        "*/Editor/Data/PlaybackEngines/AndroidPlayer/SDK/platform-tools/" + exe)]
    for place in places:
        if (place / exe).is_file():
            return str(place / exe)
    return None


def run(cmd, timeout=30):
    try:
        done = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
        return done.returncode, done.stdout.decode("utf-8", "replace").replace("\r\n", "\n")
    except subprocess.TimeoutExpired as e:
        return 124, (e.stdout or b"").decode("utf-8", "replace") + "\n[timed out]\n"
    except OSError as e:
        return 127, str(e)


def fastboot(tool, *args, timeout=30, serial=None):
    if not args or args[0] not in FASTBOOT_ALLOWED:
        raise ValueError(f"fastboot {' '.join(args)}: only {sorted(FASTBOOT_ALLOWED)} are allowed")
    return run([tool, *(["-s", serial] if serial else []), *args], timeout)


def getvar(tool, key, serial=None):
    code, text = fastboot(tool, "getvar", key, serial=serial)
    found = re.findall(r"^(?:\(bootloader\) )?" + re.escape(key) + r":[ \t]*(\S+)[ \t]*$", text, re.M)
    return found[0] if code == 0 and len(found) == 1 else None


def fastboot_devices(tool):
    _, text = fastboot(tool, "devices")
    return [line.split()[0] for line in text.splitlines() if re.search(r"\sfastboot\b", line)]


def redact(text):
    secret = r"[\w.\-]*(?:serial|imei|meid|macaddr|mac_addr|wifimac|btmac|bt_addr|bdaddr|android_id|device_id|[._]cid|[._]uid)[\w.\-]*"
    text = re.sub(r"(?i)(\[" + secret + r"\]:\s*\[)[^\]\n]*", r"\1removed", text)
    text = re.sub(r"(?i)\b(" + secret + r"\s*[:=][ \t]*)[^\s\[]\S*", r"\1removed", text)
    return re.sub(r"\b(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b", "removed", text)


def new_log(name):
    folder = LOGS / (time.strftime("%Y-%m-%d-%H%M%S-") + name)
    folder.mkdir(parents=True)
    return folder
