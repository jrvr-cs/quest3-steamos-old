#!/usr/bin/env python3
"""Checks q2buttons' button timing and LED colours, q2vrdash's power menu geometry and menu button and q2usbpc's log zip on a PC,
and that src/init/init carries the same q2buttons text."""
import json, math, os, re, struct, subprocess, sys, tempfile, types, zipfile
from pathlib import Path
R = Path(__file__).resolve().parent.parent / 'image/src'
sys.modules.setdefault('pwd', types.ModuleType('pwd'))   # Windows has none; only main() uses it
src = (R / 'prof/q2buttons').read_text(encoding='utf-8')
q = {'__name__': 'q2buttons'}; exec(compile(src, 'q2buttons', 'exec'), q)
P, U, D = q['KEY_POWER'], q['KEY_VOLUP'], q['KEY_VOLDOWN']

def run(events, end, pointing=False, **kw):
    """events: (time, key, value); polls every 50 ms like the daemon.  Returns [(time, action)]."""
    k = q['Keys'](**kw); out = []; ev = sorted(events, key=lambda e: e[0]); t = 0.0
    while t <= end:
        while ev and ev[0][0] <= t: e = ev.pop(0); out += [(round(t, 2), a) for a in k.feed(e[1], e[2], t, pointing)]
        out += [(round(t, 2), a) for a in k.tick(t)]; t += 0.05
    return out
names = lambda r: [a for _, a in r]

with tempfile.TemporaryDirectory() as d:   # the buttons' names on a Quest 2 and a Quest 3S, and something that is no button
    f = Path(d, 'devices'); f.write_text(''.join(f'N: Name="{n}"\nH: Handlers=kbd event{i} \n\n' for i, n in enumerate(('qpnp_pon', 'gpio-keys', 'pmic_pwrkey', 'pmic_resin', 'Xbox Wireless Controller'))))
    q['open'] = lambda *_: f.open(); assert sorted(q['devices']()) == [f'/dev/input/event{i}' for i in range(4)]; del q['open']
assert names(run([(0, P, 1), (.3, P, 0)], 12)) == ['tap']
assert names(run([(0, P, 1), (3, P, 0)], 12)) == ['menu'], 'letting go after the menu opened must not also sleep'
r = run([(0, P, 1), (15, P, 0)], 16)
assert names(r) == ['menu', 'force', 'off'] and 2 <= r[0][0] <= 2.1 and 8 <= r[1][0] <= 8.1 and r[2][0] < 9.4, r
r = run([(0, P, 1), (8.4, P, 0)], 12); assert names(r) == ['menu', 'force', 'off'] and r[2][0] < 8.5, 'off as soon as the button is let go'
assert names(run([(0, P, 1)], 6.5, force_s=6)) == ['menu', 'force']
assert names(run([(0, P, 0)], 12)) == [], 'release of the press that switched the headset on'
assert names(run([(0, P, 1), (.2, P, 2), (.4, P, 0)], 12)) == ['tap'], 'kernel key repeat is ignored'
assert names(run([(0, U, 1), (.1, U, 0)], 2)) == ['vol+'] and names(run([(0, D, 1), (.1, D, 0)], 2)) == ['vol-']
r = names(run([(0, U, 1), (1.02, U, 0)], 3)); assert 4 <= len(r) <= 6 and set(r) == {'vol+'}, r
assert names(run([(0, U, 1), (.1, U, 0), (1, D, 1), (1.1, D, 0)], 3, True)) == ['click', 'click']
r = names(run([(0, D, 1), (1.02, D, 0)], 3, True)); assert r and set(r) == {'vol-'}, 'holding while pointing = volume, no click'
for pt in (False, True):
    r = names(run([(0, U, 1), (.1, D, 1), (3, U, 0), (3.1, D, 0)], 5, pt)); assert r.count('pc') == 1 and 'click' not in r and len(r) <= 2, r
assert 'pc' not in names(run([(0, U, 1), (.1, D, 1), (1, U, 0), (1.1, D, 0)], 5))
# both volume buttons together, briefly = SteamVR menu, volume as it was
for a, b, back in ((U, D, 'vol-'), (D, U, 'vol+')):
    up = {U: 'vol+', D: 'vol-'}[a]
    assert names(run([(0, a, 1), (.1, b, 1), (.3, a, 0), (.4, b, 0)], 3)) == [up, back, 'dash'], 'the step taken back'
    assert names(run([(0, a, 1), (.1, b, 1), (.3, b, 0), (.4, a, 0)], 3)) == [up, back, 'dash'], 'either released first'
    assert names(run([(0, a, 1), (.1, b, 1), (.3, a, 0), (.4, b, 0)], 3, True)) == ['dash'], 'menu open: no click, no volume'
    assert 'dash' not in names(run([(0, a, 1), (1, b, 1), (1.2, a, 0), (1.3, b, 0)], 3)), 'second key late'
    assert 'dash' not in names(run([(0, a, 1), (.1, b, 1), (1.5, a, 0), (1.6, b, 0)], 3)), 'held'
    assert names(run([(0, a, 1), (.1, b, 1), (.2, a, 0), (.3, a, 1), (.4, a, 0), (.5, b, 0)], 3)).count('dash') == 1, 'one per gesture'
d = q['dim']
assert d((0, 255, 0), '') == (0, 13, 0) and d((255, 70, 0), 'x') == (13, 4, 0) and d((255, 70, 0), '100') == (255, 70, 0) and d((255, 70, 0), '0') == (0, 0, 0)
c = q['led_color']
assert c(50, 'Charging') == (255, 70, 0) and c(95, 'Charging') == c(100, 'Full') == (0, 255, 0)
assert c(10, 'Discharging') == c(5, 'Charging') == (255, 0, 0) and c(50, 'Discharging') == c(95, 'Discharging') == (0, 0, 0)

init = (R / 'init/init').read_text(encoding='utf-8')
body = init.split("<<'Q2BUTTONS'\n", 1)[1].split('\nQ2BUTTONS\n', 1)[0] + '\n'
assert body == src, 'src/init/init and src/prof/q2buttons differ'
assert '[ ! -e "$NR/var/lib/q2/nobuttons" ] || rm -f "$NR/etc/systemd/logind.conf.d/q2-buttons.conf"' in init, 'nobuttons must give the power button back to logind'

# power menu: wherever the head looks when it opens, looking at a tile's centre picks that tile
dash = init.split("<<'Q2VRDASH_EOF'\n", 1)[1].split('\nQ2VRDASH_EOF\n', 1)[0]
compile(dash, 'q2vrdash', 'exec')
m = {}; exec(dash.split('# ---- desk-430: power menu and centre dot\n', 1)[1].split('# menu-math end', 1)[0], m)
def head(yaw, pitch, roll, pos):
    cy, sy, cp, sp, cr, sr = (f(a) for a in (yaw, pitch, roll) for f in (math.cos, math.sin))
    x, y, z = (cy, 0, -sy), (sy * sp, cp, cy * sp), (sy * cp, -sp, cy * cp)      # yaw about up, then pitch
    return m['matrix']([cr * a + sr * b for a, b in zip(x, y)], [cr * b - sr * a for a, b in zip(x, y)], z, pos)
for yaw in (0, 1, 2.5, -3):
    for pitch in (0, .6, -.9, 1.55):
        for roll in (0, .3):
            h = head(yaw, pitch, roll, (.4, 1.6, -2)); pose = m['menu_pose'](h); c = [m['column'](pose, i) for i in range(4)]
            for i in range(3):
                for j in range(3): assert abs(m['dot'](c[i], c[j]) - (i == j)) < 1e-9, 'not a rotation'
            assert m['dot'](m['cross'](c[0], c[1]), c[2]) > .99
            px = m['gaze_px'](h, pose); assert abs(px[0] - 790) < 1e-6 and abs(px[1] - 240) < 1e-6, px
            assert m['tile_at'](px) == -1, 'nothing chosen until the head moves'
            for i in range(4):                       # turn the head to each tile, from a little further left
                at = m['column'](m['tile_pose'](pose, i), 3); eye = [a - .1 * b for a, b in zip(m['column'](h, 3), c[0])]
                z = m['norm']([e - a for e, a in zip(eye, at)]); x = m['norm'](m['cross'](c[1], z))
                assert m['tile_at'](m['gaze_px'](m['matrix'](x, m['cross'](z, x), z, eye), pose)) == i
            assert m['gaze_px'](m['matrix']([-a for a in c[0]], c[1], [-a for a in c[2]], m['column'](h, 3)), pose) is None, 'looking away'
assert abs(m['column'](m['menu_pose'](head(0, 0, .4, (0, 0, 0))), 0)[1]) < 1e-9, 'level although the head is tilted'

# SteamVR menu: our own call only when SteamVR has not answered the button itself
d = {}; code = dash.split("SHM = ", 1)[1].split("IDX_VISIBLE", 1)[0]
exec('import os, struct\nSHM = ' + code + dash.split('def read_buttons', 1)[1].join(['def read_buttons', '']).split('\napi = None\n', 1)[0], d)
# Hidden dashboards still track Touch activity without reading pose or pointer files.
from io import BytesIO
reads = []
pose = bytearray(388)
def gaze_file(path, mode):
    reads.append(path)
    return BytesIO({'/dev/shm/q2pose': pose, '/dev/shm/q2ptr': bytes(24)}[path])
g = dict(struct=struct, open=gaze_file, visible=lambda: False)
exec('hand_cnt = None' + dash.split('hand_cnt = None', 1)[1].split('def mailbox', 1)[0], g)
ctl = bytearray(144)
assert not g['pointing'](10, ctl) and not g['pointing'](13, ctl)
ctl[136] = 1
assert not g['pointing'](14, ctl)
g['visible'] = lambda: True
assert not g['pointing'](16, ctl) and not reads
assert g['pointing'](17, ctl) and reads == ['/dev/shm/q2pose', '/dev/shm/q2ptr']
for slot in (256, 384):
    pose[:] = bytes(388)
    struct.pack_into('<I', pose, slot, 0x4c54434d)
    assert not g['pointing'](18, ctl)
def menu(presses, native=None, start=False):
    """presses: (down, up) times; native: SteamVR toggles this long after a release.  -> (dashboard shown at the end, our calls)"""
    k = d['Press'](); shown = start; ours = 0; t = 0.0; todo = sorted(u + native for _, u in presses) if native is not None else []
    while t < 6:
        while todo and todo[0] <= t: shown = not shown; todo.pop(0)
        if k.step(t, {'left': False, 'right': any(a <= t < b for a, b in presses)}, shown): shown = not shown; ours += 1
        t += .02
    return shown, ours
for start in (False, True):
    assert menu([(1, 1.2)], None, start) == (not start, 1), 'SteamVR does nothing: we do'
    for delay in (0, .05, .5): assert menu([(1, 1.2)], delay, start) == (not start, 0), 'SteamVR did it: hands off'
    assert menu([(1, 1.2), (3, 3.2)], None, start) == (start, 2) and menu([(1, 1.2), (3, 3.2)], .1, start) == (start, 0)
    assert menu([(1, 1.2), (1.5, 1.7)], .1, start) == (start, 0), 'two quick presses'
    assert menu([(1, 2.5)], None, start) == (start, 0), 'held = recenter'
# desk-442: while a PC streams, every short press counts at once, for its own hand; held = recenter
def stream_presses(ps):
    k = d['Press'](); out = []; t = 0.0
    while t < 6:
        h = k.step(t, {x: any(a <= t < b for y, a, b in ps if y == x) for x in ('left', 'right')}, False, True)
        if h: out.append((h, round(t, 1)))
        t += .02
    return out
assert stream_presses([('left', 1, 1.2), ('right', 2, 2.2), ('left', 3, 4.5)]) == [('left', 1.2), ('right', 2.2)]
# A second hand tapping Menu must not turn a held recenter into a short press.
for held, tap in [('left', 'right'), ('right', 'left')]:
    assert stream_presses([(held, 1, 2.5), (tap, 2, 2.2)]) == [(tap, 2.2)]
    k = d['Press']()
    for t in (0, 1, 2, 2.2, 2.5):
        assert k.step(t, {held: 1 <= t < 2.5, tap: 2 <= t < 2.2}, False) is None
    assert k.step(4, {held: False, tap: False}, False) == tap
k = d['Press'](); k.step(0, {'left': True}, False); k.step(.2, {'left': False}, False)
assert [k.step(t / 10, {'left': False}, False, True) for t in range(3, 20)] == [None] * 17, 'a stream that starts just after a press'
# our own open is checked, then asked for by name, then given up with a reason
def opening(shown_at, keys):
    o = d['Opening'](); o.start(0.0, keys); out = []; t = 0.0
    while t < 20: r = o.step(t, t >= shown_at); out += [r] if r else []; t += .02
    return out
assert opening(.3, [b'a']) == ['open'] and opening(2, [b'a', b'b']) == [b'a', 'open'] and opening(99, [b'a', b'b']) == [b'a', b'b', 'fail'] and opening(99, []) == ['fail']
# function table positions, from Valve's openvr_capi.h v2.2.3 (027), v2.12.14 (028) and v2.18.4 (029)
API = {'_028': (0, 1, 11, 20, 22, 33, 35, 43, 44, 48, 50, 52, 63, 68, 72, 23, 31, 51, 66), '_027': (0, 1, 10, 19, 21, 32, 34, 41, 42, 46, 48, 50, 61, 66, 70, 22, 30, 49, 64),
       '_029': (0, 1, 11, 20, 22, 33, 35, 43, 44, 49, 51, 53, 64, 70, 74, 23, 31, 52, 67)}
s = {}; exec('def slot' + dash.split('def slot', 1)[1].split('\ntry:', 1)[0], s)
for ver, want in API.items(): assert tuple(s['slot']('FnTable:IVROverlay' + ver, i) for i in API['_028']) == want, ver
used = {int(x.split(',')[0]) for x in dash.split('ovl(')[1:] if x[0].isdigit()}
assert used | {68, 72} == set(API['_028']), used
ctl = bytearray(4096); struct.pack_into('<d', ctl, 136 + 96, 8.0)
assert d['read_buttons'](ctl, False) == (0, {'right': True, 'left': False})
oss = bytearray(544); struct.pack_into('<I', oss, 8, 4); struct.pack_into('<2I', oss, 0xa8, 1, 1 << 2)      # left: connected, buttons
assert d['read_buttons'](oss, True) == (4, {'right': False, 'left': True})
struct.pack_into('<2I', oss, 0x148, 1, 1 << 1); struct.pack_into('<I', oss, 0xac, 1 << 1)
assert d['read_buttons'](oss, True) == (4, {'right': True, 'left': False})
oss[8] = 5; assert d['read_buttons'](oss, True) is None, 'being written'

# the whole of q2vrdash against a make-believe SteamVR: requests are answered with and without a power menu
import ctypes as C, time as T
class Done(BaseException): pass
def vrdash(ver, menu_ok, opens_on, end=9.0, shows=False, refuse=0, stream=False, press=()):
    """opens_on: the overlay key SteamVR reacts to (None = never); stream: a PC streams; press: hands that press their menu button, 1 s apart.  -> (ShowDashboard calls, log, files left in /run/q2req)"""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = tmp.replace(os.sep, '/'); os.makedirs(tmp + '/tmp/q2vr'); os.makedirs(tmp + '/req'); os.makedirs(tmp + '/proc')
        open(tmp + '/tmp/q2vr/pid', 'w').close(); open(tmp + '/lib.so', 'w').close()
        Path(tmp + '/req/menu').write_text('1 dash\n')                   # an old request
        os.makedirs(tmp + '/dev/shm'); ctl = bytearray(4096); ctls = [0]
        def buttons(t):                                                  # the controllers' shared memory
            struct.pack_into('<I', ctl, 0, ctls[0]); ctls[0] += 2
            for h, at in (('left', 8), ('right', 136)):
                struct.pack_into('<d', ctl, at + 96, 8.0 * any(x == h and 1003 + i <= t < 1003.2 + i for i, x in enumerate(press)))
            with open(tmp + '/dev/shm/q2ctl', 'r+b' if os.path.exists(tmp + '/dev/shm/q2ctl') else 'wb') as f: f.write(ctl)
        if press: buttons(0)
        if stream: open(tmp + '/dev/shm/q2pcvr.on', 'w').close()
        clock = [1000.0]; calls = []; shown = [shows]; tries = [0]; sent = []; keep = []; said = []
        def f(res, args, fn): c = C.CFUNCTYPE(res, *args)(fn); keep.append(c); return C.cast(c, C.c_void_p).value
        def show(k):
            calls.append(k); shown[0] = shown[0] if k is not None and k != opens_on else k is not None
        def find(k, h): h[0] = 7 if k in (b'valve.steam.gamepadui.main', b'valve.steam.desktop') else 0; return 0 if h[0] else 12
        def create(k, n, h): h[0] = 5; tries[0] += 1; return 0 if menu_ok and tries[0] > refuse else 17
        table = (C.c_void_p * 90)(*[f(C.c_int, (), lambda: 0)] * 90); at = API[ver]
        for i, v in ((0, f(C.c_int, (C.c_char_p, C.POINTER(C.c_uint64)), find)), (1, f(C.c_int, (C.c_char_p, C.c_char_p, C.POINTER(C.c_uint64)), create)),
                     (9, f(C.c_bool, (C.c_uint64, C.c_void_p, C.c_uint32), lambda *a: False)), (13, f(C.c_bool, (), lambda: shown[0])), (14, f(None, (C.c_char_p,), show)),
                     (15, f(C.c_int, (C.c_uint64, C.POINTER(C.c_float)), lambda h, x: x.__setitem__(0, 2.5) or 0)), (16, f(C.c_int, (C.c_uint64, C.POINTER(C.c_float)), lambda h, b: 0)),
                     (17, f(C.c_int, (C.c_uint64, C.POINTER(C.c_float)), lambda h, m: [m.__setitem__(0, 1280), m.__setitem__(1, 1080)] and 0)),
                     (18, f(C.c_int, (C.c_uint64, C.POINTER(C.c_uint32), C.POINTER(C.c_uint32)), lambda h, w, t: [w.__setitem__(0, 1920), t.__setitem__(0, 1080)] and 0))): table[at[i]] = v
        system = (C.c_void_p * 60)(*[f(None, (C.c_int, C.c_float, C.c_void_p, C.c_uint32), lambda *a: None)] * 60)
        class Fn:
            def __init__(s, fn): s.fn = fn
            def __call__(s, *a): return s.fn(*a)
        def iface(name, err):
            return C.addressof(table) if name == b'FnTable:IVROverlay' + ver.encode() else C.addressof(system) if name == b'FnTable:IVRSystem_026' else (setattr(err._obj, 'value', 105), None)[1]
        class Conn:                                                      # SteamVR's web socket: only the page's own message closes the menu
            def __enter__(s): return s
            def __exit__(s, *a): pass
            def recv(s, n): return b'HTTP/1.1 101 Switching Protocols\r\n\r\n'
            def sendall(s, b):
                if b[:1] == b'\x81':
                    n = b[1] & 127; assert b[1] & 128 and n < 126 and len(b) == 6 + n; m = bytes(x ^ b[2 + i % 4] for i, x in enumerate(b[6:]))
                    head, box, body = m.split(b' ', 2); assert head == b'mailbox_send'
                    sent.append(json.loads(body)['type'])
                    if box == b'vrwebui_dashboard': shown[0] = False
                    else: assert box == b'svl/client'
                else: assert b'Origin: http://127.0.0.1:27062\r\n' in b and b.endswith(b'\r\n\r\n')
        sk = types.SimpleNamespace(create_connection=lambda *a: Conn())
        lib = types.SimpleNamespace(VR_InitInternal2=Fn(lambda *a: 1), VR_GetGenericInterface=Fn(iface), VR_ShutdownInternal=Fn(lambda: None))
        def sleep(n):
            clock[0] += n
            if press: buttons(clock[0])
            if not press and 1002 <= clock[0] < 1002 + n: Path(tmp + '/req/menu').write_text('2 dash\n')
            if clock[0] > 1000 + end: raise Done
        # Substitute only original paths. On Linux the replacement itself starts with /tmp/.
        code = dash.replace('prot=mmap.PROT_READ', 'access=mmap.ACCESS_READ')
        code = re.sub(r"'/(tmp/|dev/|proc|run/q2req')",
                      lambda m: repr(tmp + '/req') if m[1] == "run/q2req'" else "'" + tmp + '/' + m[1], code)
        ct = types.ModuleType('ctypes'); ct.__dict__.update(C.__dict__); ct.CDLL = lambda n: lib
        tm = types.SimpleNamespace(time=lambda: clock[0], sleep=sleep, strftime=T.strftime)
        real = sys.modules['ctypes'], sys.modules['time'], sys.stdout; rsock = sys.modules.get('socket'); sys.modules['socket'] = sk; uid = getattr(os, 'getuid', None); os.environ['Q2VR_OPENVR_LIB'] = tmp + '/lib.so'
        os.getuid = lambda: 1000
        sys.modules['ctypes'], sys.modules['time'] = ct, tm; sys.stdout = types.SimpleNamespace(write=said.append, flush=lambda: None)
        try: exec(compile(code, 'q2vrdash', 'exec'), g := {'__name__': '__main__'})
        except Done: pass
        finally:
            if g.get('mm'): g['mm'].close()

            sys.modules['ctypes'], sys.modules['time'], sys.stdout = real; del os.environ['Q2VR_OPENVR_LIB']
            if rsock: sys.modules['socket'] = rsock
            else: del sys.modules['socket']
            if uid: os.getuid = uid
            else: del os.getuid
        vrdash.sent = sent; return calls, ''.join(said), sorted(os.listdir(tmp + '/req'))
for ver in API:
    for menu_ok in (True, False):
        calls, said, left = vrdash(ver, menu_ok, b'')
        assert calls == [b''] and 'dashboard open after' in said and 'ui' in left and ('power menu ready' in said) == menu_ok, (ver, menu_ok, calls, said, left)
        assert 'request:' not in said and 'power menu failed' not in said, said
        assert said.count('menu window valve.steam.gamepadui.main: picture 1920x1080, shape 1280x1080, part shown 1.000 x 1.000, 2.50 m wide - SQUISHED') == 1, said
calls, said, left = vrdash('_028', True, b'valve.steam.gamepadui.main'); assert calls == [b'', b'valve.steam.gamepadui.main'] and 'open after' in said, said
calls, said, left = vrdash('_028', False, None); assert len(calls) == 3 and 'does NOT open: Steam is not running' in said and 'steam' in left, (calls, said, left)

# desk-438: closing = SteamVR's own message, never ShowDashboard; a refused power menu is tried again
calls, said, left = vrdash('_028', True, b'', shows=True); assert calls == [] and vrdash.sent == ['hide_dashboard_requested'] and 'close dashboard' in said, (calls, vrdash.sent, said)
calls, said, left = vrdash('_028', True, b'', refuse=1); assert 'no power menu (try 1)' in said and 'power menu ready' in said, said
# desk-442: two menus while a PC streams: right = the headset's, left = the PC's, and never both
O, C_, T_ = ('remote_dashboard_' + x for x in ('open', 'close', 'toggle')); H = 'hide_dashboard_requested'
for press, shows, want in ((('left', 'left'), False, ([], [T_, T_])), (('right', 'right'), False, ([b''], [C_, H])), (('right', 'left', 'right'), False, ([b'', b''], [C_, H, O, C_]))):
    calls, said, left = vrdash('_028', True, b'', stream=True, press=press); assert (calls, vrdash.sent) == want, (press, calls, vrdash.sent, said)
calls, said, left = vrdash('_028', True, b'', stream=True, press=('none',), shows=True); assert (calls, vrdash.sent) == ([], [C_, H]), 'the page Steam leaves open: closed once'
calls, said, left = vrdash('_028', True, b'', press=('left', 'none', 'right')); assert (calls, vrdash.sent) == ([b''], [H]), ('no stream: both open the one menu', calls, vrdash.sent)
# Meta's tracking stops when its watchdog finds one of these words in the kernel log: q2fw must not print them
fw = init.split("<<'Q2FW_EOF'", 1)[1].split('\nQ2FW_EOF\n', 1)[0]; got = []
class Kmsg:
    def write(s, x): got.append(x)
ns = {'re': re, 'open': lambda *a: Kmsg()}; exec('def log(m):' + fw.split('def log(m):', 1)[1].split('\ndef ', 1)[0], ns)
ns['log']('a.swd jedi_archive.bin syncboss.bin update_firmware q2fw-refused SWDx msm_irqbalance.conf')
assert not re.search(r'(?i)swd|update_firmware|syncboss\.bin|jedi|_archive|q2fw-refused', got[0]) and 'msm_irqbalance.conf' in got[0], got
assert fw.rstrip().splitlines()[-1].startswith("open('/tmp/q2fw.vendor.done', 'w')"), 'the marker comes after the scan'

# logs: one zip that fits in a chat message, without crash dumps
prog = init.split("<<'Q2ZIP_EOF'", 1)[1].split('\n', 1)[1].split('\nQ2ZIP_EOF\n', 1)[0]
with tempfile.TemporaryDirectory() as tmp:
    logs = os.path.join(tmp, 'logs'); os.makedirs(os.path.join(logs, 'dumps'))
    for name, data in (('small.txt', b'x' * 9), ('a.bin', os.urandom(6000000)), ('b.bin', os.urandom(6000001)), ('dumps/x.dmp', b'secret'), ('0-SEND-THIS.zip', bytes(99))):
        with open(os.path.join(logs, name), 'wb') as f: f.write(data)
    subprocess.run([sys.executable, '-c', prog, logs, os.path.join(tmp, 'o.zip')], check=True)
    assert sorted(zipfile.ZipFile(os.path.join(tmp, 'o.zip')).namelist()) == ['a.bin', 'small.txt'] and os.path.getsize(os.path.join(tmp, 'o.zip')) < 10000000
assert m['tile_at']((1300, 200)) == 3 and m['tile_at']((600, 60)) == -1 and m['tile_at']((410, 200)) == -1 and m['tile_at']((900, 400)) == 2
# desk-445: "Connect to SteamVR on your PC?" - the real Menu class with overlay functions that only take notes
with tempfile.TemporaryDirectory() as tmp:
    import ctypes, struct, time
    flt, i32, u32, u64 = ctypes.c_float, ctypes.c_int, ctypes.c_uint32, ctypes.c_uint64
    g = dict(m, ctypes=ctypes, struct=struct, os=os, time=time, REQ=tmp, flt=flt, i32=i32, u32=u32, u64=u64, M34=flt * 12, MENU_CLOSE_S=20.0, log=lambda *a: None, visible=lambda: False)
    g['request'] = lambda: ['', '']; exec('class Menu:' + dash.split('\nclass Menu:', 1)[1].split('\nhand_cnt = None', 1)[0], g); M = g['Menu']
    def menu():
        x = M.__new__(M); x.on = set(); x.show_o = lambda h: x.on.add(h) or 0; x.hide_o = lambda h: x.on.discard(h) or 0; x.place = lambda *a: 0; x.ev = []
        def poll(h, buf, n):
            if h != x.panel or not x.ev: return False
            typ, px, py = x.ev.pop(0); struct.pack_into('<I', buf, 0, typ); struct.pack_into('<2f', buf, 12, px, m['PANEL'][1] - py); return True
        x.poll = poll; x.view = [1., 0, 0, 0, 0, 1., 0, 1.6, 0, 0, 1., 0]; x.head = lambda: x.view
        x.power, x.ask, x.tile, x.dot = 1, 2, 3, 4; x.panel = 1; x.q = x.last = x.pose = x.words = None; x.moved = x.looked = x.laser = x.until = x.wrote = 0.0; x.hot = -1; x.dot_on = False; x.seq = ''
        return x
    q = os.path.join(tmp, 'pcvr'); an = q + '-answer'
    def ask(n): open(q, 'w').write(n)
    def said():
        try: r = open(an).read(); os.unlink(an); return r
        except OSError: return None
    for px, want in (((600, 250), '7 yes'), ((980, 250), '7 no'), ((200, 250), None), ((1300, 250), None), ((790, 250), None)):
        x = menu(); ask('7'); x.step(100.0, False, ['', '']); assert 2 in x.on and 1 not in x.on, 'shown'
        x.ev = [(300, *px), (301, *px)]; x.step(100.1, False, ['', '']); assert said() == want and (2 in x.on) == (want is None), (px, want)
        if want: x.step(101.0, False, ['', '']); assert 2 not in x.on, 'answered: not shown again'
    os.unlink(q); x.step(102.0, False, ['', ''])
    x = menu(); ask('8'); t = 100.0
    while t < 400: x.step(t, False, ['', '']); t += 0.3
    assert 2 in x.on and said() is None, 'lies on the desk: still there when it is put on'
    k = 0
    while 2 in x.on and k < 200: k += 1; a_ = k * 0.03; x.view = [math.cos(a_), 0, math.sin(a_), 0, 0, 1., 0, 1.6, -math.sin(a_), 0, math.cos(a_), 0]; x.step(t, False, ['', '']); t += 0.3
    assert 40 < k < 80 and said() == '8 no', ('worn and not answered: closes', k)
    x = menu(); ask('9'); x.step(100.0, False, ['', '']); os.unlink(q); x.step(100.5, False, ['', '']); assert 2 not in x.on and said() is None, 'unplugged'
    ask('10'); x.step(101.0, False, ['', '']); assert 2 in x.on, 'the next question'
    # desk-449: a click left from the last time chooses nothing when a panel opens; a click on the open one does
    os.unlink(q); x = menu(); x.ev = [(301, 980, 250)]; x.step(100.0, False, ['1', 'open']); assert 1 in x.on and not x.ev and not os.path.exists(os.path.join(tmp, 'power')), 'old click'
    x.ev = [(300, 1300, 250), (301, 1300, 250)]; x.step(100.1, False, ['1', 'open']); assert 1 not in x.on, 'cancel closes it'
    ask('11'); x = menu(); x.ev = [(301, 600, 250)]; x.step(100.0, False, ['', '']); assert 2 in x.on and said() is None, 'old click on the question'
# desk-449: step() of the main loop: the stream's end is seen without any controller, and a broken request leaves the power menu alone
with tempfile.TemporaryDirectory() as tmp:
    got = []; st = os.path.join(tmp, 'on')
    g = dict(os=os, time=time, REQ=tmp, STREAM=st, log=lambda *a: None, request=lambda: ['5', ''], check_opening=lambda now: None, make_menu=None, menu_tries=99, menu_next=0,
             pointing=lambda now, ctl: got.append(ctl) or False, visible=lambda: False, Press=dict, pc_menu=None, opening=None, hide=None, show=None, timings=None, tuner=None, shapes=None, t_timing=0, t_tune=0)
    exec('mm = None' + dash.split('\nmm = None', 1)[1].split('\n# desk-445: the buttons 50 times', 1)[0], g)
    class PM:
        def step(s, now, pointing, pending): got.append(pending)
    pm = g['power_menu'] = PM(); open(st, 'w').close(); g['step'](); assert g['streams'] and got == [None, ['5', '']], got
    os.unlink(st); g['step'](); assert g['streams'] is None and g['power_menu'] is pm, 'the stream is over'
    def broken(): raise ValueError('x')
    g['request'] = broken; g['step'](); assert g['power_menu'] is pm and got[-1][0] == '5', 'the power menu stays'
    g.update(mm=b'x' * 200, oss=False); g['step'](); assert got[-2] == b'x' * 200; g['oss'] = True; g['step'](); assert got[-2] is None
print('ok')
