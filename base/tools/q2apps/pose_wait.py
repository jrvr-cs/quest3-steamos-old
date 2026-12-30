#!/usr/bin/python3
"""Wait briefly for fresh Meta 6DoF poses before q2-vr.service starts q2vrd.

The q2hmd driver reads /dev/shm/q2pose with a u32 seqlock at +0, 'META' at +96,
an update counter at +100 and a CLOCK_MONOTONIC timestamp (double) at +104.  It
accepts the position only while -0.1 < now - timestamp < 0.3 s.  This helper
uses the same layout and signed-age window, but also requires two fresh
snapshots whose counter and timestamp both advance, so a stale prior pose left
by an earlier q2metapose run is never mistaken for live tracking.

Every exit path is success (fail open): systemd's ExecStartPre must not keep
SteamVR from starting.  Skips disabled/non-live islands and recovery/fallback
markers immediately.
"""
import argparse
import math
import os
import struct
import sys
import time
from collections import namedtuple

POSE_PATH = '/dev/shm/q2pose'
ISLAND_OFF = '/var/lib/q2/island_off'
ISLAND_MODE = '/var/lib/q2/island_mode'
RECOVERY_MARKERS = (
    ('/run/q2island/stop', 'manual island stop/recovery'),
    ('/run/q2-tracking-recovered', 'tracking recovery used'),
    ('/home/steamos/.config/q2-hand-mode', 'hand-mode fallback'),
)
OFF_SEQ = 0
OFF_MAGIC = 96
OFF_COUNTER = 100
OFF_TIME = 104
MIN_SIZE = 128
MAGIC_META = 0x4154454d  # b'META'
AGE_MIN = -0.1            # driver: age > -0.1 and age < 0.3
AGE_MAX = 0.3
DEFAULT_TIMEOUT = 80.0    # below systemd's 90 s TimeoutStartSec
POLL_INTERVAL = 0.05

Pose = namedtuple('Pose', 'seq counter timestamp')


def log(message):
    line = 'q2posewait: ' + message
    try:
        print(line, flush=True)
    except Exception:
        pass
    try:
        with open('/dev/kmsg', 'w', encoding='utf-8') as f:
            f.write(line + '\n')
    except OSError:
        pass


def _at(root, path):
    return os.path.join(root, path.lstrip('/')) if root else path


def skip_reason(root=''):
    """Why this startup should not wait for Meta poses, or None to wait."""
    if os.path.exists(_at(root, ISLAND_OFF)):
        return 'island disabled (%s)' % ISLAND_OFF
    try:
        with open(_at(root, ISLAND_MODE), 'r', encoding='utf-8', errors='ignore') as f:
            raw = f.read(64)
    except OSError:
        raw = ''
    mode = ''.join(c for c in raw if 'a' <= c <= 'z') or 'live'  # as q2island-wait
    if mode != 'live':
        return 'island mode is %r, not live' % mode
    for path, why in RECOVERY_MARKERS:
        if os.path.exists(_at(root, path)):
            return '%s (%s)' % (why, path)
    return None


def read_pose(path=POSE_PATH):
    """One seqlock snapshot of q2pose: (Pose, None) or (None, reason)."""
    try:
        with open(path, 'rb', buffering=0) as f:
            b = f.read(MIN_SIZE)
            if len(b) < MIN_SIZE:
                return None, 'pose file short (%d of %d bytes)' % (len(b), MIN_SIZE)
            seq = struct.unpack_from('<I', b, OFF_SEQ)[0]
            if seq & 1:
                return None, 'seqlock busy (odd %d)' % seq
            magic = struct.unpack_from('<I', b, OFF_MAGIC)[0]
            counter = struct.unpack_from('<I', b, OFF_COUNTER)[0]
            timestamp = struct.unpack_from('<d', b, OFF_TIME)[0]
            f.seek(0)
            tail = f.read(4)
            if len(tail) < 4 or struct.unpack_from('<I', tail, 0)[0] != seq:
                return None, 'seqlock changed during read'
    except FileNotFoundError:
        return None, 'pose file absent (%s)' % path
    except OSError as e:
        return None, 'cannot read %s: %s' % (path, e.strerror or e)
    if magic != MAGIC_META:
        return None, 'no META magic (got 0x%08x)' % magic
    if not math.isfinite(timestamp):
        return None, 'non-finite META timestamp'
    return Pose(seq, counter, timestamp), None


def age_problem(age):
    """Driver-compatible signed freshness check: None if fresh, else reason."""
    if not math.isfinite(age):
        return 'non-finite pose age'
    if age <= AGE_MIN:
        return 'timestamp %.3f s ahead of monotonic clock (age %.3f s)' % (-age, age)
    if age >= AGE_MAX:
        return 'stale timestamp (age %.3f s)' % age
    return None


def wait_for_pose(timeout=DEFAULT_TIMEOUT, interval=POLL_INTERVAL, pose_path=POSE_PATH,
                  root='', now=time.monotonic, sleep=time.sleep, reader=read_pose, logger=log):
    """Wait for fresh advancing META poses. Returns True ready/skipped, False timeout. Never raises on timeout."""
    skip = skip_reason(root)
    if skip:
        logger('skipping pose wait: %s; continuing immediately' % skip)
        return True
    start = now()
    deadline = start + max(0.0, timeout)
    logger('waiting up to %.0f s for fresh advancing META 6DoF poses in %s' % (timeout, pose_path))
    prev = None
    last = 'no sample yet'
    while True:
        t = now()
        snap, why = reader(pose_path)
        if snap is None:
            prev = None
            last = why or 'no META pose'
        else:
            age = t - snap.timestamp
            bad = age_problem(age)
            if bad:
                prev = None
                last = bad
            else:
                if prev is not None and snap.counter != prev.counter and snap.timestamp > prev.timestamp:
                    logger('fresh META 6DoF poses flowing after %.1f s (counter %d, age %.3f s); continuing'
                           % (t - start, snap.counter, age))
                    return True
                if prev is None:
                    last = 'fresh META pose seen once (counter %d, age %.3f s); waiting for it to advance' % (snap.counter, age)
                else:
                    last = ('META pose not advancing (counter %d -> %d, timestamp %+.3f s, age %.3f s)'
                            % (prev.counter, snap.counter, snap.timestamp - prev.timestamp, age))
                prev = snap
        if t >= deadline:
            logger('timeout after %.1f s: %s; starting SteamVR without waiting (fail open)' % (t - start, last))
            return False
        sleep(min(max(0.001, interval), max(0.0, deadline - t)))


def main(argv=None):
    ap = argparse.ArgumentParser(description='Delay q2-vr.service until fresh META poses flow (fail open).')
    ap.add_argument('--timeout', type=float, default=DEFAULT_TIMEOUT)
    ap.add_argument('--interval', type=float, default=POLL_INTERVAL)
    ap.add_argument('--pose', default=POSE_PATH)
    ap.add_argument('--root', default='')
    a = ap.parse_args(argv)
    try:
        wait_for_pose(timeout=a.timeout, interval=a.interval, pose_path=a.pose, root=a.root)
    except Exception as e:
        log('error: %r; continuing SteamVR startup (fail open)' % (e,))
    return 0


if __name__ == '__main__':
    sys.exit(main())
