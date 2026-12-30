import argparse
import re
import sys
import time

from common import ROOT

GROUPS = {
    "all": "",
    "steamvr": r"q3s-(vr|vrd|room|pose|gpuwarp|sound)\b",
    "game": r"q3s-(game|memory|power: (GPU|memory))",
    "tracking": r"q3s-(tracking|level|pose|motion)\b",
    "start": r"q3s(-init|-loading|-desk|-kms|-vrd|-steam)?:",
    "errors": r"error|fail|crash|fatal|segfault|undefined|not used|does not|Oops|panic|BUG|oom",
}
QUIET = re.compile(r"blu_|backlight_timing|vsync_timing|measured_fps|syncboss|Unknown symbol|_LSM_|q3s-sound: (ACDB|ATS|AGM|gsl|COFI|audio_log|Diag)")


def newest():
    found = sorted((ROOT / "logs").glob("*-steamos/*/kernel.log"), key=lambda p: p.stat().st_mtime)
    return found[-1] if found else None


def wanted(line, rule, everything):
    if not everything and QUIET.search(line):
        return False
    return not rule or bool(rule.search(line))


def choose():
    names = list(GROUPS)
    print("What do you want to see?")
    for n, name in enumerate(names, 1):
        print(f"  {n}  {name}")
    answer = input("Number, or a word to search for (Enter: all): ").strip()
    if not answer:
        return ""
    if answer.isdigit() and 1 <= int(answer) <= len(names):
        return GROUPS[names[int(answer) - 1]]
    return GROUPS.get(answer.lower(), re.escape(answer))


def follow(rule, everything, once=False):
    path, handle, rest = None, None, b""
    try:
        while True:
            latest = newest()
            if latest and latest != path:
                if handle:
                    handle.close()
                path, handle, rest = latest, open(latest, "rb"), b""
                print(f"--- {path.relative_to(ROOT)}", flush=True)
            data = handle.read() if handle else b""
            if data:
                *lines, rest = (rest + data).split(b"\n")
                for line in lines:
                    text = line.decode("utf-8", "replace").rstrip()
                    if wanted(text, rule, everything):
                        print(text, flush=True)
            elif once:
                return
            else:
                if not path:
                    print("Waiting for SteamOS to start (5-boot-steamos.bat) ...", flush=True)
                time.sleep(0.5 if path else 5)
    finally:
        if handle:
            handle.close()


def main():
    ap = argparse.ArgumentParser(description="Shows the headset's log live.")
    ap.add_argument("what", nargs="?", help=", ".join(GROUPS) + ", or a word to search for")
    ap.add_argument("--everything", action="store_true", help="also lines that repeat all the time")
    ap.add_argument("--once", action="store_true", help="stop at the end of the log")
    options = ap.parse_args()
    rule = choose() if options.what is None else GROUPS.get(options.what.lower(), re.escape(options.what))
    try:
        follow(re.compile(rule, re.I) if rule else None, options.everything, options.once)
    except KeyboardInterrupt:
        sys.exit()


if __name__ == "__main__":
    main()
