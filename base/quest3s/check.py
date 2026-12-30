#!/usr/bin/env python3
"""check.py: the parts of a Quest 3S that only a person can try. It says what to press or move, waits for it, and writes down what came.

On the headset's desktop, as root, without SteamVR:   DISPLAY=:0 xterm -fa Monospace -fs 24 -e /opt/q3s/check
Only some of it:  /opt/q3s/check "left controller" "left position"
The questions about the lenses need the whole screen:  xterm -fa Monospace -fs 48 -geometry 41x20+0+0 -e /opt/q3s/check sharp single straight
Only the grid with one big word, no questions:  the same with  -e /opt/q3s/check grid
The answers go to /var/log/q3s/check.txt and to the kernel log. Meta's tracking is started if it is off, and stopped again.
"""
import glob
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import textwrap
import time

CTL, POSE, HAPTIC = "/dev/shm/q2ctl", "/dev/shm/q2pose", "/dev/shm/q2haptic"   # q2ctlinput.py, metapose.c, haptics.c
LOG = "/var/log/q3s/check.txt"
WAIT = 60         # seconds for each step
FAR = 0.25        # m that count as moved
JUMP = 0.15       # m between two looks: the tracker corrected itself, nobody moved
VOLUME_UP, VOLUME_DOWN, POWER = 115, 114, 116
BUTTONS = (("X", "Y", "stick (push it in)", "menu"), ("A", "B", "stick (push it in)", "Meta"))
HANDS = ("left", "right")


def presses(data):
    """The keys that went down, from what an input device gives (struct input_event)."""
    return {code for _, _, kind, code, value in struct.iter_unpack("<qqHHi", data) if (kind, value) == (1, 1)}


def nodes(text):
    """The headset's own buttons in /proc/bus/input/devices."""
    return re.findall(r'Name="(?:gpio-keys|pmic_pwrkey|pmic_resin)"[^\0]*?Handlers=[^\n]*?(event\d+)', text)


def shared(path, size):
    """A copy of a shared file whose first number is odd while it is written; None if it is not there."""
    try:
        with open(path, "rb", buffering=0) as f:
            for _ in range(100):
                f.seek(0); data = f.read(size)
                f.seek(0)
                if len(data) == size and not data[0] & 1 and f.read(4) == data[:4]:
                    return data
    except OSError:
        pass


class Headset:
    def __init__(self):
        self.events = [os.open("/dev/input/" + e, os.O_RDONLY | os.O_NONBLOCK) for e in nodes(open("/proc/bus/input/devices").read())]

    def keys(self):
        got = set()
        for fd in self.events:
            try:
                got |= presses(os.read(fd, 24 * 64))
            except BlockingIOError:
                pass
        return got

    def lens(self):
        """The slider's place: 0 and 1 are the ends that the factory measured."""
        read = lambda f: float(open(f).read())
        low, high = (read(f"/var/lib/q3s/ipdcal/IPD_{end}_ADC") for end in ("MIN", "MAX"))
        return (read(glob.glob("/sys/bus/i2c/drivers/ak09973/*/iio:device*/in_magn_z_raw")[0]) - low) / (high - low)

    def controller(self, hand):
        """packets so far, trigger, grip, stick x, stick y, buttons"""
        data = shared(CTL, 264)
        v = struct.unpack_from("<16d", data, 8 + hand * 128) if data else [0] * 16
        return v[0], v[8], v[9], v[10], v[11], int(v[12])

    def place(self, what):
        """Direction and position of the head (None) or a hand, if they are not older than 0.3 s."""
        data = shared(POSE, 512)
        if not data:
            return None
        if what is None:
            known, then = data[96:100] == b"META", struct.unpack_from("<d", data, 104)[0]
            q, p = struct.unpack_from("<4d", data, 8), struct.unpack_from("<3d", data, 72)
        else:
            at = 256 + what * 128
            known, then = data[at:at + 4] == b"MCTL", struct.unpack_from("<d", data, at + 8)[0]
            q, p = struct.unpack_from("<4d", data, at + 16), struct.unpack_from("<3d", data, at + 48)
        return (q, p) if known and abs(time.monotonic() - then) < 0.3 else None

    def shake(self, hand):
        with open(HAPTIC, "r+b", buffering=0) as f:   # for reading too: then it does not wait for a reader
            f.write(struct.pack("<ifq", hand, 1.0, time.monotonic_ns() + 10 ** 9))


# Each step looks again after every yield and returns once it saw what it asked for. What it yields is said if that never comes.

def key(headset, wanted):
    headset.keys()
    others = set()
    while True:
        got = headset.keys()
        if wanted in got:
            return ""
        others |= got
        if wanted is None and got - {VOLUME_UP, VOLUME_DOWN, POWER}:
            return "key " + " ".join(map(str, sorted(got)))
        yield "came instead: key " + " ".join(map(str, sorted(others))) if others else "nothing came"


def lens(headset):
    seen = []
    while True:
        seen.append(headset.lens())
        if max(seen) - min(seen) > 0.8:
            return "%.0f to %.0f %%" % (min(seen) * 100, max(seen) * 100)
        yield "only %.0f to %.0f %%" % (min(seen) * 100, max(seen) * 100)


def grid(words):
    """Lines over the whole window and the words in its middle: at the edge of a lens nobody can read."""
    wide, high = shutil.get_terminal_size()
    wide, high = wide - 1, high - 3
    rows = ["".join(("┼" if x % 8 == 0 else "─") if y % 4 == 0 else "│" if x % 8 == 0 else " " for x in range(wide)) for y in range(high)]
    text = [""] + [part for line in words.split("\n") for part in textwrap.wrap(line, 22) or [""]] + [""]
    for y, line in enumerate(text, (high - len(text)) // 2):
        rows[y] = rows[y][:(wide - 24) // 2] + line.center(24) + rows[y][(wide - 24) // 2 + 24:]
    return "\n" + "\n".join(rows)


def told(headset):
    """What only eyes can tell."""
    headset.keys()
    while True:
        got = headset.keys()
        if VOLUME_UP in got:
            return "by eye"
        if VOLUME_DOWN in got:
            raise ValueError("not by eye")
        yield "no answer"


def awake(headset, hand):
    before = headset.controller(hand)[0]
    while headset.controller(hand)[0] <= before:
        yield "not connected"
    return ""


def button(headset, hand, bit):
    others = 0
    while headset.controller(hand)[5]:   # still down from the step before
        yield "a button stays down"
    while True:
        got = headset.controller(hand)[5]
        if got & 1 << bit:
            return ""
        others |= got
        yield "came instead: " + ", ".join(n for i, n in enumerate(BUTTONS[hand]) if others >> i & 1) if others else "nothing came"


def pull(headset, hand, which):
    most = 0
    while True:
        most = max(most, headset.controller(hand)[which])
        if most > 0.9:
            return ""
        yield "only %.0f %%" % (most * 100)


def stick(headset, hand):
    xs, ys = [0], [0]
    while True:
        _, _, _, x, y, _ = headset.controller(hand)
        xs.append(x); ys.append(y)
        text = "x %+.2f to %+.2f, y %+.2f to %+.2f" % (min(xs), max(xs), min(ys), max(ys))
        if min(max(xs), -min(xs), max(ys), -min(ys)) > 0.8:
            return text
        yield "only " + text


def shaken(headset, hand):
    while headset.controller(hand)[1] > 0.2:
        yield "the trigger stays down"
    looks = 0
    while headset.controller(hand)[1] < 0.9:
        if looks % 100 == 0:   # every 2 s
            headset.shake(hand)
        looks += 1
        yield "not felt"
    return ""


def found(headset, what):
    while not headset.place(what):
        yield "no position"
    return ""


def moved(headset, what):
    start = last = None
    text = "no position"
    while True:
        now = headset.place(what)
        if now:
            if last is None or math.dist(last[1], now[1]) > JUMP:
                start = now
            last = now
            turn = 2 * math.degrees(math.acos(min(1, abs(sum(a * b for a, b in zip(start[0], now[0]))))))
            text = "%.0f cm, turned %.0f degrees" % (math.dist(start[1], now[1]) * 100, turn)
            if math.dist(start[1], now[1]) > FAR:
                return text
        yield text


def groups(h):
    """(what to try, what to say, the step). In a group with True nothing more is tried once its first step fails."""
    yield False, [
        ("volume up", "Press VOLUME UP on the headset once", key(h, VOLUME_UP)),
        ("volume down", "Press VOLUME DOWN on the headset once", key(h, VOLUME_DOWN)),
        ("extra button", "Press the headset's extra button (not volume, not power) once", key(h, None)),
        ("lens slider", "Move the lenses all the way together, then all the way apart", lens(h)),
    ]
    answer = "\n\nVOLUME UP = yes\nVOLUME DOWN = no"
    yield False, [
        ("sharp", grid("Is this sharp?" + answer), told(h)),
        ("single", grid("One grid, not two?" + answer), told(h)),
        ("straight", grid("Move the lenses. Do the lines stay straight?" + answer), told(h)),
    ]
    yield True, [
        ("head found", "Hold the headset still in a lit room", found(h, None)),
        ("head position", "Move the headset 30 cm to one side", moved(h, None)),
    ]
    for hand, name in enumerate(HANDS):
        side = name.upper()
        yield True, [
            (name + " controller", f"Press any button on the {side} controller until this goes on", awake(h, hand)),
            *((f"{name} {b}", f"{side} controller: press {b}", button(h, hand, i)) for i, b in enumerate(BUTTONS[hand])),
            (name + " trigger", f"{side} controller: pull the TRIGGER all the way", pull(h, hand, 1)),
            (name + " grip", f"{side} controller: squeeze the GRIP all the way", pull(h, hand, 2)),
            (name + " stick round", f"{side} controller: turn the stick round its edge", stick(h, hand)),
            (name + " vibration", f"{side} controller: pull the trigger if it shakes. If not, wait", shaken(h, hand)),
            (name + " position", f"Hold the {side} controller in front of the headset and move it 30 cm sideways", moved(h, hand)),
        ]
    # last: it may open Steam's power menu
    yield False, [("power button", "Tap the POWER button on the headset, do not hold it", key(h, POWER))]


def run(headset, say, note, only=(), sleep=time.sleep, clock=time.monotonic):
    """Goes through all steps, or those whose names start with one of `only`; returns how many worked and how many there are."""
    good = count = 0
    for gate, steps in groups(headset):
        steps = [s for s in steps if not only or s[0].startswith(only)]
        for i, (name, words, step) in enumerate(steps):
            count += 1
            say(words)
            end, text = clock() + WAIT, "nothing came"
            while clock() < end:
                try:
                    text = next(step)
                except StopIteration as done:
                    good += 1
                    note(name + ": yes" + (", " + done.value if done.value else ""))
                    break
                except (OSError, IndexError, ValueError, ZeroDivisionError) as e:
                    note(f"{name}: NO, {e!r}")
                    break
                sleep(0.02)
            else:
                note(f"{name}: NO, {text}")
                if gate and i == 0:
                    for later, _, _ in steps[1:]:
                        count += 1
                        note(later + ": not tried")
                    break
    return good, count


def main():
    if os.geteuid():
        raise SystemExit("as root, please: sudo /opt/q3s/check")
    if sys.argv[1:] == ["grid"]:
        input(grid("HELLO"))
        return
    log, kernel = open(LOG, "w"), open("/dev/kmsg", "w")

    def note(line):
        print("   ", line, flush=True)
        for f in (log, kernel):
            print("q3s-check:", line, file=f, flush=True)

    ours = subprocess.run(["systemctl", "is-active", "--quiet", "q3s-meta"]).returncode != 0
    if ours:
        print("Starting the tracking, this takes half a minute ...", flush=True)
        subprocess.run(["bash", "/opt/q3s/meta/island-inner.sh", "live"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(30)
    try:
        headset = Headset()
        print("\n>>> Ready? Press VOLUME UP on the headset to begin", flush=True)
        while not headset.keys():
            time.sleep(0.05)
        good, count = run(headset, lambda words: print(f"\n>>> {words}", flush=True), note, tuple(sys.argv[1:]))
        note(f"{good} of {count} worked")
    finally:
        if ours:
            subprocess.run(["systemctl", "stop", "q3s-meta"])
    input("\nDone. Enter closes this window.")


if __name__ == "__main__":
    main()
