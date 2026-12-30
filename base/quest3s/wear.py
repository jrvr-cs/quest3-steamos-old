#!/usr/bin/env python3
"""Quest 3S: what the headset's movement says. It has no proximity sensor, but Meta's tracking always runs.

Recentering, by metapose.c: straight ahead and the height were set when tracking started, maybe on a desk. So once when the headset is
put on after that, and whenever a menu button is held for 1.2 s or the extra button is pressed.
Waking from the port's sleep mode (docs/SLEEP.md) when it is picked up. It has to lie still first: the power button also works while it is worn."""
import math, os, re, struct, subprocess, time

STILL, PICKED_UP = 3, 15   # degrees within 2 s
HELD = 1.2


def turn(a, b):
    return math.degrees(2 * math.acos(min(1, abs(sum(x * y for x, y in zip(a, b))))))


class Wake:
    """step() every half second with the head's rotation; true when it was picked up."""
    def __init__(self):
        self.last, self.still = [], 0

    def step(self, asleep, rotation):
        if not asleep:
            self.__init__()
            return False
        self.last = (self.last + [rotation])[-5:]
        t = max(turn(q, rotation) for q in self.last)
        if t < STILL:
            self.still += 1
        elif self.still < 20:   # not lying still for 10 s yet
            self.still = 0
        elif t > PICKED_UP:
            self.__init__()
            return True
        return False


class Center:
    """step() every tenth of a second; true when to recenter."""
    def __init__(self):
        self.held, self.count, self.fresh, self.last = 0, 0, False, []

    def step(self, menu, count, rotation):
        """menu: a menu button is down. count: poses since tracking started, 0 without."""
        self.held = self.held + 1 if menu else 0
        if count < self.count or not self.count:   # tracking started
            self.fresh, self.last = count > 0, []
        self.count = count
        if self.held == round(HELD * 10):
            self.fresh = False
            return True
        if self.fresh:   # on a head: about upright, never quite still, not swung around. For 3 s
            w, x, y, z = rotation
            self.last = (self.last + [rotation])[-31:] if 1 - 2 * (x * x + z * z) > .85 else []
            halves = self.last[::5]
            if len(halves) == 7 and all(.05 < turn(a, b) < 20 for a, b in zip(halves, halves[1:])):
                self.fresh = False
                return True
        return False


def read(name, size):
    """A piece of the port's shared files; an odd or changed number at its start: it was being written."""
    with open(name, "rb") as f:
        while True:
            d = os.pread(f.fileno(), size, 0)
            if not d[0] & 1 and os.pread(f.fileno(), 4, 0) == d[:4]:
                return d


def presses(events, key=227):
    """Whether these input events have a press of the extra button. Nothing else uses it."""
    return any(struct.unpack_from("<HHi", events, i + 16) == (1, key, 1) for i in range(0, len(events) - 23, 24))


def main():
    wake, center, n = Wake(), Center(), 0
    keys_dev = [os.open("/dev/input/" + e, os.O_RDONLY | os.O_NONBLOCK) for e in
                re.findall(r'Name="gpio-keys"[^\0]*?Handlers=[^\n]*?(event\d+)', open("/proc/bus/input/devices").read())]
    while True:
        time.sleep(.1)
        n += 1
        try:
            pose, keys = read("/dev/shm/q2pose", 104), read("/dev/shm/q2ctl", 264)
        except OSError:   # not there yet
            continue
        extra = False
        for d in keys_dev:
            try:
                extra |= presses(os.read(d, 24 * 64))
            except BlockingIOError:
                pass
        rotation, count = struct.unpack_from("<4d", pose, 8), struct.unpack_from("<I", pose, 100)[0] if pose[96:100] == b"META" else 0
        if center.step(any(int(struct.unpack_from("<d", keys, 8 + 128 * h + 96)[0]) & 8 for h in (0, 1)), count, rotation) or extra:
            print("recentering", flush=True)
            open("/run/q2metarecenter", "w").close()
        if n % 5 == 0:
            try:
                asleep = open("/run/q3ssleep/state").read().strip() == "standby"
            except OSError:
                asleep = False
            if wake.step(asleep, rotation):
                print("picked up: waking", flush=True)
                subprocess.run(["q3ssleep", "wake"])


if __name__ == "__main__":
    main()
