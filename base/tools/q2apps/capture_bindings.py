"""User-configurable capture chords from the Touch inputs published in /dev/shm/q2ctl.

The shipped producers (q2headtrack in image/src/init/init and tracking-kit's q2ctlinput) write a
4096-byte seqlock buffer: a u32 sequence at offset 0 (odd while writing), then 16 little-endian
doubles per hand at +8 (left) and +136 (right):
  0 counter, 1..4 aim quaternion, 5..7 angular velocity, 8 trigger (0..1), 9 grip (0..1),
  10/11 stick x/y, 12 buttons (bit0 A/X, bit1 B/Y, bit2 stick, bit3 Menu/Oculus),
  13 touch bits, 14 battery %, 15 reserved.

Only the grip and the non-system taps are offered here.  Bit3 is the system button that SteamVR,
q2vrdash and q2headtrack already use (dashboard and 1.2 s recenter), and every trigger/button also
reaches SteamVR and games.  camera.py can only observe q2ctl; it cannot consume inputs.
"""
import json, math, os, struct, time
from collections import namedtuple
from pathlib import Path

SAMPLE_SIZE = 264                     # through the right hand (16 doubles per hand)
HAND_OFFSET = {'left': 8, 'right': 136}
CONFIG_NAME = 'q2-capture-bindings.json'

GRIPS = ('left_grip', 'right_grip')
TAPS = ('left_trigger', 'right_trigger', 'left_x', 'left_y', 'right_a', 'right_b', 'left_stick', 'right_stick')
ACTIONS = ('photo', 'record')
ACTION_NAMES = {'photo': 'Screenshot', 'record': 'Record / stop'}
SYSTEM_TOKENS = ('left_menu', 'right_oculus')
TOKEN_LABELS = {
    'left_grip': 'Left grip', 'right_grip': 'Right grip',
    'left_trigger': 'Left trigger', 'right_trigger': 'Right trigger',
    'left_x': 'X', 'left_y': 'Y', 'right_a': 'A', 'right_b': 'B',
    'left_stick': 'Left stick', 'right_stick': 'Right stick',
}
RESERVED = {
    frozenset(('left_grip', 'left_x')): 'Files',
    frozenset(('left_grip', 'left_y')): 'Camera',
}

def _chords():
    return tuple((g, t) for g in GRIPS for t in TAPS if frozenset((g, t)) not in RESERVED)
CHORDS = _chords()

def default_bindings():
    return {'photo': ('right_grip', 'right_a'), 'record': ('right_grip', 'right_b')}

def chord_key(chord):
    chord = parse_chord(chord) if isinstance(chord, str) else tuple(chord)
    return '%s+%s' % chord

def chord_label(chord):
    grip, tap = parse_chord(chord) if isinstance(chord, str) else tuple(chord)
    return '%s + %s' % (TOKEN_LABELS[grip], TOKEN_LABELS[tap])

def parse_chord(value):
    parts = [p.strip() for p in value.split('+')] if isinstance(value, str) else list(value)
    if len(parts) != 2:
        raise ValueError('Choose one grip and one trigger or button')
    if any(p in SYSTEM_TOKENS for p in parts):
        raise ValueError('Oculus/Menu is a system button: dashboard or recenter')
    if any(p not in GRIPS and p not in TAPS for p in parts):
        raise ValueError('Unknown controller input')
    if parts[0] == parts[1]:
        raise ValueError('Choose two different inputs')
    grips = [p for p in parts if p in GRIPS]
    if len(grips) != 1:
        raise ValueError('Hold one grip plus one trigger or button')
    chord = (grips[0], next(p for p in parts if p != grips[0]))
    if frozenset(chord) in RESERVED:
        raise ValueError('%s is already used for %s' % (chord_label(chord), RESERVED[frozenset(chord)]))
    return chord

def validate_bindings(raw):
    if not isinstance(raw, dict):
        raise ValueError('Invalid capture bindings')
    out = {}
    for action in ACTIONS:
        if action not in raw:
            raise ValueError('Missing %s binding' % action)
        out[action] = parse_chord(raw[action])
    if out['photo'] == out['record']:
        raise ValueError('%s is already used by %s' % (chord_label(out['photo']), ACTION_NAMES['record']))
    return out

def assign(bindings, action, chord):
    if action not in ACTIONS:
        raise ValueError('Unknown capture action')
    chord = parse_chord(chord)
    new = validate_bindings(bindings)
    for other in ACTIONS:
        if other != action and new[other] == chord:
            raise ValueError('%s is already used by %s' % (chord_label(chord), ACTION_NAMES[other]))
    new[action] = chord
    return new

def config_path():
    return Path.home() / '.config' / CONFIG_NAME

def file_signature(path=None):
    """The file's bytes, or None when it does not exist; cheap enough for the poll loops."""
    try:
        return (Path(path) if path else config_path()).read_bytes()
    except OSError:
        return None

def load_bindings(path=None):
    path = Path(path) if path else config_path()
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
        return validate_bindings(raw)
    except (OSError, ValueError, TypeError, UnicodeError):
        return default_bindings()

def save_bindings(bindings, path=None):
    path = Path(path) if path else config_path()
    clean = validate_bindings(bindings)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    data = {'version': 1, 'photo': chord_key(clean['photo']), 'record': chord_key(clean['record'])}
    tmp.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
    os.replace(tmp, path)
    return clean

Hand = namedtuple('Hand', 'counter trigger grip buttons touch')
Sample = namedtuple('Sample', 'seq left right')

def parse_sample(data):
    """Decode a stable q2ctl snapshot, or None if it is short, odd or malformed."""
    if len(data) < SAMPLE_SIZE:
        return None
    seq = struct.unpack_from('<I', data, 0)[0]
    if seq & 1:
        return None
    hands = []
    for side in ('left', 'right'):
        vals = struct.unpack_from('<16d', data, HAND_OFFSET[side])
        if not all(math.isfinite(v) for v in vals):
            return None
        trigger, grip = vals[8], vals[9]
        if not (-0.05 <= trigger <= 1.05 and -0.05 <= grip <= 1.05) or vals[0] < 0:
            return None
        hands.append(Hand(int(vals[0]), max(0.0, min(1.0, trigger)), max(0.0, min(1.0, grip)),
                          int(vals[12]) & 0x0f, int(vals[13]) & 0x0f))
    return Sample(seq, hands[0], hands[1])

class Event:
    __slots__ = ('action', 'left_new', 'right_new', 'left_buttons', 'right_buttons', 'left_grip', 'right_grip')
    def __init__(self, action, left_new, right_new, left_buttons, right_buttons, left_grip, right_grip):
        self.action = action
        self.left_new = left_new
        self.right_new = right_new
        self.left_buttons = left_buttons
        self.right_buttons = right_buttons
        self.left_grip = left_grip
        self.right_grip = right_grip

_BUTTON_TOKENS = {
    'left': {0: 'left_x', 1: 'left_y', 2: 'left_stick'},
    'right': {0: 'right_a', 1: 'right_b', 2: 'right_stick'},
}

class Detector:
    """Edge detector for configurable chords plus the panel's older button navigation.

    A hand is fresh only while its q2ctl counter changes; a frozen/disconnected hand is released
    after `stale` seconds and its next fresh sample is only a baseline, so a held button across a
    disconnect cannot fire.  Every fresh episode starts with a baseline sample (no action), and a
    capture action fires only on a single unambiguous chord completion.
    """
    DOWN = 0.8
    UP = 0.5
    def __init__(self, bindings=None, stale=1.0, clock=time.monotonic):
        self.bindings = validate_bindings(bindings or default_bindings())
        self.stale = stale
        self.clock = clock
        self.reset()

    def set_bindings(self, bindings):
        clean = validate_bindings(bindings)
        if clean != self.bindings:
            self.bindings = clean
            self.reset()

    def reset(self):
        self._last = {'left': None, 'right': None}
        self._changed = {'left': None, 'right': None}
        self._stale = {'left': True, 'right': True}
        self._analog = {}
        self._buttons = {'left': 0, 'right': 0}
        self._down = set()
        self._last_sample = None

    def expire(self, now):
        if self._last_sample is not None and now - self._last_sample >= self.stale:
            self.reset()

    def observe(self, sample, now):
        if sample is None:
            self.reset()
            return self._event(None, 0, 0, 0, 0, False, False)
        self._last_sample = now
        transition = {}
        for side, hand in (('left', sample.left), ('right', sample.right)):
            counter = hand.counter
            prev_counter = self._last[side]
            if prev_counter is None:
                if counter == 0:
                    self._stale[side] = True
                    self._changed[side] = None
                    transition[side] = False
                else:
                    self._last[side] = counter
                    self._changed[side] = now
                    self._stale[side] = False
                    transition[side] = True
            elif counter != prev_counter:
                self._last[side] = counter
                self._changed[side] = now
                transition[side] = self._stale[side]
                self._stale[side] = False
            else:
                transition[side] = False
                if self._changed[side] is not None and now - self._changed[side] >= self.stale:
                    self._stale[side] = True

        current = set()
        buttons_now = {'left': 0, 'right': 0}
        buttons_new = {'left': 0, 'right': 0}
        for side, hand in (('left', sample.left), ('right', sample.right)):
            tokens = (side + '_grip', side + '_trigger')
            if self._stale[side]:
                for tok in tokens:
                    self._analog[tok] = False
                self._buttons[side] = 0
                continue
            if transition[side]:
                for tok in tokens:
                    self._analog[tok] = False
                self._buttons[side] = 0
            for tok, value in ((tokens[0], hand.grip), (tokens[1], hand.trigger)):
                held = self._analog.get(tok, False)
                if value >= self.DOWN:
                    held = True
                elif value <= self.UP:
                    held = False
                self._analog[tok] = held
                if held:
                    current.add(tok)
            raw_buttons = hand.buttons & 0x0f
            buttons_now[side] = raw_buttons
            if transition[side]:
                buttons_new[side] = 0
            else:
                buttons_new[side] = raw_buttons & ~self._buttons[side] & 3
            self._buttons[side] = raw_buttons
            for bit, tok in _BUTTON_TOKENS[side].items():
                if raw_buttons & (1 << bit):
                    current.add(tok)

        previous = set(self._down)
        for side in ('left', 'right'):
            if self._stale[side] or transition[side]:
                for tok in (side + '_grip', side + '_trigger'):
                    previous.discard(tok)
                for tok in _BUTTON_TOKENS[side].values():
                    previous.discard(tok)
            if transition[side]:
                previous |= {tok for tok in current if tok.startswith(side + '_')}
        rises = current - previous
        self._down = current

        candidates = [a for a, (g, t) in self.bindings.items() if t in rises and g in current]
        active = [a for a, (g, t) in self.bindings.items() if g in current and t in current]
        action = candidates[0] if len(candidates) == 1 and len(active) == 1 else None
        return self._event(action, buttons_new['left'], buttons_new['right'], buttons_now['left'], buttons_now['right'],
                           'left_grip' in current, 'right_grip' in current)

    @staticmethod
    def _event(action, left_new, right_new, left_buttons, right_buttons, left_grip, right_grip):
        return Event(action, left_new, right_new, left_buttons, right_buttons, left_grip, right_grip)
