#!/usr/bin/env python3
"""desk-445: the programs that run next to SteamVR all the time: which CPUs they give to whom, and that they do nothing when there is nothing to do."""
import os, re, sys, tempfile
sys.stdout.reconfigure(encoding='utf-8'); sys.dont_write_bytecode = True
R = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
rd = lambda p: open(os.path.join(R, p), encoding='utf-8', newline='').read().replace('\r\n', '\n')
init = rd('image/src/init/init'); src = rd('image/src/prof/q2vraffinity')
assert init.split("<<'Q2VRAFF'\n", 1)[1].split('\nQ2VRAFF\n', 1)[0] + '\n' == src, 'src/init/init and src/prof/q2vraffinity differ'
os.sched_setaffinity = getattr(os, 'sched_setaffinity', None); m = {'__name__': 'x'}; exec(src, m)
S = b'/home/steamos/.local/share/Steam/steamrtarm64/'
with tempfile.TemporaryDirectory() as t:
    def proc(pid, cmd, **threads):
        for n, c in {**{'t%d' % pid: 'main'}, **threads}.items():
            d = os.path.join(t, str(pid), 'task', n[1:]); os.makedirs(d, exist_ok=True); open(os.path.join(d, 'comm'), 'w').write(c + '\n')
        open(os.path.join(t, str(pid), 'cmdline'), 'wb').write(cmd)
    proc(1, b'/sbin/init\0'); proc(10, b'/opt/steamvr/bin/linuxarm64/vrcompositor\0', t11='RenderThread')
    proc(20, S + b'steam\0-gamepadui\0'); proc(30, S + b'steamwebhelper.q2real\0--type=renderer\0')
    proc(40, S + b'steamwebhelper.q2real --type=gpu-process --x=1\0', t41='VizCompositorTh', t42='ThreadPoolForeg')      # as Chromium rewrites it
    proc(50, b'python3\0/usr/bin/q2vrdash\0'); proc(60, b'/bin/sh\0-c\0' + S + b'steam\0'); proc(70, b'')
    put = {}; calls = []; first = {}
    new = lambda: m['Places'](t.replace(os.sep, '/'), lambda tid, c: (put.__setitem__(tid, list(c)), calls.append(tid)), nice=lambda tid, n: first.__setitem__(tid, n))
    x = new()
    x.step()
    six, big = list(range(6)), [4, 5, 6]
    assert put == {10: [6, 7], 11: [6, 7], 20: six, 30: [2, 3, 4, 5, 6], 40: [2, 3, 4, 5, 6], 41: big, 42: [2, 3, 4, 5, 6], 50: [0, 1, 2, 3]}, put
    assert first == {10: -10, 11: -10} and not x.awake(), 'only the compositor goes first'
    proc(80, b'/opt/steamvr/bin/linuxarm64/vrserver\0--keepalive\0', t81='x'); x.step()
    assert first == {10: -10, 11: -10, 80: -5, 81: -5} and 80 not in put, 'then vrserver, on any core'
    # desk-450: idle cores only doze while SteamVR runs, not while sleep mode has stopped it
    for st, want in (('S', True), ('T', False), ('Z', False), ('R', True)):
        open(os.path.join(t, '10', 'stat'), 'w').write('10 (a) b) %s 1 1' % st); assert x.awake() == want, st
    dev = os.path.join(t, 'dev'); off = os.path.join(t, 'off'); open(dev, 'wb').close(); z = m['Doze'](dev, off)
    z.set(True); f = z.f; z.set(True); assert z.f is f and not f.closed and open(dev, 'rb').read() == (100).to_bytes(4, 'little'), 'kept open'
    z.set(False); assert f.closed and z.f is None
    z.set(True); open(off, 'w').close(); z.set(True); assert z.f is None, 'the setting works at once'
    os.remove(off); z = m['Doze'](os.path.join(t, 'none', 'x'), off); z.set(True); assert z.f is None, 'no such file: goes on'
    calls.clear(); x.step(); assert calls == [], 'nothing new: nothing done'
    proc(10, b'/opt/steamvr/bin/linuxarm64/vrcompositor\0', t12='new'); x.step(); assert calls == [12], 'a new thread'
    calls.clear(); proc(60, S + b'steamwebhelper\0'); y = new(); y.step(); proc(70, b'/x/vrcompositor\0'); calls.clear(); y.step(); assert calls == [70], 'a script that became a program'
    calls.clear(); [x.step() for _ in range(10)]; assert sorted(set(calls)) == sorted(set(put)), 'once a minute everything again'
print('ok: CPUs')

# desk-446: a game's busiest threads
assert not m['is_game'](b'A=1\0SteamGameId=250820\0') and not m['is_game'](b'SteamGameId=0\0') and not m['is_game'](b'XSteamGameId=5\0') and m['is_game'](b'A=1\0SteamGameId=620980\0')
assert m['busiest']({1: .9, 2: .8, 3: .5, 4: .4, 5: .1}, set()) == {1, 2, 3}
assert m['busiest']({1: .9, 2: .8, 3: .5, 4: .4}, {4}) == {1, 2, 4}, 'no change back and forth'
assert m['busiest']({1: .9, 2: .8, 3: .7, 4: .4}, {4}) == {1, 2, 3}
with tempfile.TemporaryDirectory() as t:
    now = [0.0]; mask = {}; load = {}
    def proc(pid, cmd, env, tids):
        for i in tids:
            d = os.path.join(t, str(pid), 'task', str(i)); os.makedirs(d, exist_ok=True); open(os.path.join(d, 'comm'), 'w').write('x\n'); mask[i] = set(range(2, 8)); load[i] = 0.0
        open(os.path.join(t, str(pid), 'cmdline'), 'wb').write(cmd); open(os.path.join(t, str(pid), 'environ'), 'wb').write(env)
    ticks = {}
    def go(**busy):
        for k, v in busy.items(): load[int(k[1:])] = v
        now[0] += 5
        for i in load:
            ticks[i] = ticks.get(i, 0) + load[i] * 500
            d = [e for e in os.listdir(t) if os.path.isdir(os.path.join(t, e, 'task', str(i)))][0]
            open(os.path.join(t, d, 'task', str(i), 'stat'), 'w').write('%d (a b) c) S 1 1 1 0 -1 0 0 0 0 0 %d %d 0 0 20 %d\n' % (i, ticks[i] * .75, ticks[i] * .25, own.get(i, 0)))
        x.step(); return sorted(i for i in mask if mask[i] == set(range(4, 8)))
    proc(100, b'S:\\Beat Saber.exe\0', b'SteamGameId=620980\0', range(100, 106)); proc(200, b'/usr/bin/other\0', b'A=1\0', [200])
    proc(300, b'/x/fossilize_replay\0', b'SteamGameId=620980\0', [300]); proc(400, b'wineserver\0', b'SteamGameId=620980\0', [400])
    x = m['Places'](t.replace(os.sep, '/'), lambda i, c: mask.__setitem__(i, set(c)), get=lambda i: mask[i], nice=lambda i, n: first.__setitem__(i, n), clock=lambda: now[0], hz=100)
    first = {}; own = {105: 5}; x.even = os.path.join(t, 'off')         # desk-454: a game before Steam and the background
    busy = dict(t105=.01, t100=.9, t101=.7, t102=.3, t103=.05, t200=1.0, t300=1.0, t400=.2)
    got = [go(**busy) for _ in range(5)]
    assert got[1] == [] and got[-1] == [100, 101, 102], got
    assert first == dict.fromkeys((100, 101, 102, 103, 104, 400), -4), first      # not 105, which has a priority of its own
    first.clear(); open(x.even, 'w').close(); go(**busy); assert not first; os.remove(x.even)
    assert go(t103=.4) == [100, 101, 102] and go(t103=.6) == [100, 101, 103] and mask[102] == set(range(2, 8)), 'the busier one instead'
    assert go(t100=0, t101=0, t103=0, t102=0) == [400], 'quiet ones let go; the game\'s wineserver counts too'
    mask[104] = {3}; go(t104=.9); assert mask[104] == {3}, 'a game that chose its cores itself'
    [go() for _ in range(15)]; assert mask[200] == mask[300] == set(range(2, 8)), 'not a game'
print('ok: games on the fast cores')

# desk-446: resolution per game
gs = rd('image/src/prof/q2gamescale'); assert init.split("<<'Q2GAMESCALE'\n", 1)[1].split('Q2GAMESCALE\n', 1)[0] == gs, 'src/init/init and src/prof/q2gamescale differ'
import json, subprocess
with tempfile.TemporaryDirectory() as t:
    lib = os.path.join(t, 'card'); steam = os.path.join(t, 'steam'); prog = os.path.join(t, 'gs.py'); open(prog, 'w', encoding='utf-8').write(gs)
    for d, i, n in ((steam, 250820, 'SteamVR'), (steam, 620980, 'Beat Saber'), (steam, 7, 'Proton 10.0 (ARM64)'), (lib, 42, 'Other'), (lib, 43, 'Mine')):
        os.makedirs(d + '/steamapps', exist_ok=True); open(d + '/steamapps/appmanifest_%d.acf' % i, 'w').write('"AppState"\n{\n\t"appid"\t\t"%d"\n\t"name"\t\t"%s"\n}\n' % (i, n))
    open(steam + '/steamapps/libraryfolders.vdf', 'w').write('"libraryfolders"\n{\n"0"\n{\n"path"\t\t"%s"\n}\n"1"\n{\n"path"\t\t"%s"\n}\n}\n' % (steam.replace(os.sep, '/'), lib.replace(os.sep, '/')))
    conf = os.path.join(t, 'c'); st = os.path.join(t, 's'); os.makedirs(st); json.dump({'steamvr': {'supersampleScale': 1.0}, 'steam.app.43': {'resolutionScale': 120}, 'steam.app.42': {'worldScale': .9}}, open(conf, 'w'))
    def go(p):
        r = subprocess.run([sys.executable, prog, conf, steam, str(p), st], capture_output=True, text=True); assert r.returncode == 0, r.stderr
        c = json.load(open(conf)); assert c.pop('steamvr') == {'supersampleScale': 1.0}; return c
    assert go(70) == {'steam.app.42': {'worldScale': .9, 'resolutionScale': 70}, 'steam.app.43': {'resolutionScale': 120}, 'steam.app.620980': {'resolutionScale': 70}}
    assert go(80)['steam.app.620980'] == {'resolutionScale': 80}, 'ours: changed'
    c = json.load(open(conf)); c['steam.app.620980']['resolutionScale'] = 100; json.dump(c, open(conf, 'w'))
    assert go(70)['steam.app.620980'] == {'resolutionScale': 100}, 'the user\'s: kept'
    assert go(100) == {'steam.app.42': {'worldScale': .9}, 'steam.app.43': {'resolutionScale': 120}, 'steam.app.620980': {'resolutionScale': 100}}, 'off'
    json.dump({'620980': {'scale': 55}, '42': {'scale': 100}, '43': {'scale': 60}, 'x': 5, '9': {'scale': 'rm'}}, open(st + '/games.json', 'w'))
    c = json.load(open(conf)); del c['steam.app.620980']; json.dump(c, open(conf, 'w'))
    assert go('auto') == {'steam.app.42': {'worldScale': .9, 'resolutionScale': 100}, 'steam.app.43': {'resolutionScale': 120}, 'steam.app.620980': {'resolutionScale': 55}}, 'as measured; the user\'s kept'
    assert json.load(open(st + '/set.json')) == {'42': 100, '620980': 55}
print('ok: resolution per game')

# desk-447: q2vrdash finds the resolution by measuring.  Make-believe games: ms of GPU at 100 %, of that not depending on the
# resolution, ms of processor, whether GPU and processor work one after the other
import math, types
code = init.split('# ---- desk-447: the best resolution', 1)[1].split('# game-tune end', 1)[0]
logs = []; n = {'log': logs.append, 'os': os}; exec('#' + code, n); F = 1000 / 72; COMP = 4.4
def play(gpu, base, cpu, serial, sessions=8, start=70, frame=F):
    """-> per session (%, ms between pictures, GPU ms)"""
    out = []; live = {'1': start}
    with tempfile.TemporaryDirectory() as d:
        json.dump({'1': start}, open(d + '/set.json', 'w')); T = n['Tuner'](d, frame, live.get, live.__setitem__); now = 0.0; idx = 0
        for _ in range(sessions):
            c = live['1']; tot = COMP + base + (gpu - base) * c / 100; work = cpu + tot if serial else max(cpu, tot)
            k = max(1, work / frame); lo = math.floor(k) * frame; share = k - math.floor(k)          # it waits for the next refresh: a mix of two
            gap = k * frame
            for i in range(30):
                now += 10; fr = []
                for j in range(128):
                    idx += 1; g = lo + (frame if j < 128 * share else 0); fr.append(types.SimpleNamespace(index=idx, clientInterval=g, totalRenderGpu=tot, compGpu=COMP))
                if i < 2: fr = [types.SimpleNamespace(index=x.index, clientInterval=180, totalRenderGpu=40, compGpu=COMP) for x in fr]      # loading
                T.step(now, '1', fr)
            now += 10; T.step(now, None, []); out.append((c, round(gap, 1), round(tot, 1)))
        return out, json.load(open(d + '/games.json'))['1'], json.load(open(d + '/set.json'))
smooth = lambda x: x[1] <= F * 1.08
for name, a, want in (('Beat Saber, as measured', (10.3, 1, 5, False), lambda o: o[0][0] == 70 and smooth(o[-1])),
                      ('heavy', (18, 2, 5, False), lambda o: smooth(o[-1]) or o[-1][0] == 50),
                      ('light', (4, 1, 4, False), lambda o: o[-1][0] == 100 and smooth(o[-1])),
                      ('one after the other', (8, .5, 4.5, True), lambda o: smooth(o[-1])),
                      ('processor too slow', (5, 1, 24, False), lambda o: o[-1][0] >= 90)):
    o, g, st = play(*a); print('   %-26s %s' % (name, ' '.join('%d%%:%.1f' % x[:2] for x in o))); assert want(o), (name, o, g)
    assert len({x[0] for x in o[-3:]}) == 1, ('settles', name, o); assert st == {'1': g['scale']}
    assert all(50 <= x[0] <= 100 for x in o)
# the user's own resolution, two games, no VR game
with tempfile.TemporaryDirectory() as d:
    json.dump({'1': 70}, open(d + '/set.json', 'w')); live = {'1': 90}; T = n['Tuner'](d, F, live.get, None)
    fr = lambda k, gap: [types.SimpleNamespace(index=k * 200 + j, clientInterval=gap, totalRenderGpu=30, compGpu=4) for j in range(128)]
    for k in range(1, 30): T.step(k * 10, '1', fr(k, 40)); assert T.id is None
    live['1'] = 70
    for k in range(30, 60): T.step(k * 10, '1', fr(k, 0)); assert T.id is None
    for k in range(60, 80): T.step(k * 10, None, fr(k, 40)); assert T.id is None
    assert os.listdir(d) == ['set.json']
    for k in range(80, 100): T.step(k * 10, '1', fr(k, 40))
    live['1'] = 85; T.put = None; T.step(2000, None, []); assert live == {'1': 85} and json.load(open(d + '/set.json')) == {'1': 70}, 'changed by the user meanwhile'
print('ok: resolution by measuring')

# shared memory: the real program, with a clock and files of its own
clean = init.split("<<'Q2SHM_EOF'\n", 1)[1].split('\nQ2SHM_EOF\n', 1)[0]
class Done(Exception): pass
def run(sizes, used, minutes, change=None):
    """-> (minutes in which it read the memory maps, files left)"""
    files = dict(sizes); looks = []; clock = [0]
    def sleep(n):
        clock[0] += 1
        if change and clock[0] in change: files.update(change[clock[0]])
        if clock[0] >= minutes: raise Done
    ns = {'clock': clock}
    code = clean.replace('import glob, os, time', '').replace("open(LOG, 'a')", "open(os.devnull, 'a')")
    code = re.sub(r'\ndef in_use\(\):.*?return used\n', '\n', code, flags=re.S)
    def in_use(): looks.append(clock[0]); return set(used)
    import types
    P = types.SimpleNamespace(exists=lambda f: False, isfile=lambda f: f in files, getsize=lambda f: files[f])
    fake = types.SimpleNamespace(path=P, stat=lambda f: types.SimpleNamespace(st_blocks=files[f] // 512), remove=lambda f: files.pop(f), devnull=os.devnull,
                                 sched_setscheduler=lambda *a: None, sched_param=lambda n: n, SCHED_IDLE=5)
    ns.update(os=fake, glob=types.SimpleNamespace(glob=lambda p: list(files)), time=types.SimpleNamespace(sleep=sleep, strftime=lambda f: ''), in_use=in_use)
    try: exec(code, ns)
    except Done: pass
    return looks, sorted(files)
M = 1 << 20
assert run({'a': 80 * M, 'b': 20 * M}, 'a', 300) == ([], ['a', 'b']), 'little there: never looks'
assert run({'a': 80 * M, 'b': 150 * M}, 'a', 300) == ([0, 1], ['a']), 'a lot: gone after two looks'
assert run({'a': 300 * M}, 'a', 300) == ([0], ['a']), 'a lot, all in use: one look'
assert run({'a': 300 * M}, 'a', 300, {100: {'b': 90 * M}}) == ([0, 100, 101], ['a']), 'and again when it has grown'
print('ok: shared memory')

# desk-448: idle programs give up their memory
n = {'os': os}; exec('class Idle:' + clean.split('\nclass Idle:', 1)[1].split('\nidle = Idle()', 1)[0], n)
with tempfile.TemporaryDirectory() as t:
    P = {}; w = lambda *a: open(os.path.join(t, *a[:-1]), 'w').write(a[-1])
    def proc(pid, name, mb, ticks=0, state='S', lock=0, start=5):
        P[pid] = [name, mb, ticks, state, lock, start]; os.makedirs(os.path.join(t, str(pid)), exist_ok=True); w(str(pid), 'reclaim', '')
    def go(avail=900, **busy):
        w('meminfo', 'MemTotal: 5963588 kB\nMemAvailable:    %d kB\n' % (avail << 10))
        for pid, (name, mb, ticks, state, lock, start) in P.items():
            P[pid][2] = ticks = ticks + busy.get('p%d' % pid, 0)
            w(str(pid), 'stat', '%d (%s) %s 1 1 1 0 -1 0 0 0 0 0 %d %d 0 0 20 0 1 0 %d 0 %d 0\n' % (pid, name, state, ticks // 2, ticks - ticks // 2, start, (mb + 4) * 256))
            w(str(pid), 'status', 'Name:\tx\nVmLck:\t%d kB\nRssAnon:\t%d kB\n' % (lock, mb << 10)); w(str(pid), 'reclaim', '')
        got = [int(x[0]) for x in x.step()]
        assert sorted(got) == sorted(i for i in P if open(os.path.join(t, str(i), 'reclaim')).read() == 'anon'); return sorted(got)
    proc(10, 'steamwebhelper.', 80); proc(11, 'Beat Saber.exe', 700); proc(12, 'a) b (c', 30); proc(13, 'small', 9); proc(14, 'trackingservice', 190, lock=999)
    proc(15, 'vrcompositor', 90); proc(16, 'stopped', 90, state='T')
    x = n['Idle'](t, os.path.join(t, 'off')); g = dict(p11=4000)
    assert go(2500, **g) == [] and go(2500, **g) == [], 'enough memory: nothing'
    assert go(**g) == [], 'first a whole minute of watching'
    assert go(**g) == [10, 12], 'the idle ones'
    assert [go(**g) for _ in range(9)] == [[]] * 9 and go(**g) == [10, 12] and [go(**g) for _ in range(19)] == [[]] * 19 and go(**g) == [10, 12], 'the same one after 10, 20 ... minutes'
    P[16][3] = 'S'; assert go(**g) == [] and go(p16=500, **g) == [] and go(**g) == [16], 'after sleep: watched first'
    proc(20, 'new', 50); proc(21, 'busy', 50); assert go(p21=31, **g) == [] and go(p21=31, **g) == [20]
    proc(20, 'other', 50, start=9); assert go(p21=31, **g) == [], 'another program under the same number'
    w('off', ''); assert go(**g) == [] and go(**g) == []
print('ok: idle programs')

# desk-448: gamescope's copy is on the disk
import shutil
if shutil.which('sh') and shutil.which('cmp'):
    gsc = init.split("<<'Q2GSCOPY_EOF'\n", 1)[1].split('\nQ2GSCOPY_EOF\n', 1)[0]
    with tempfile.TemporaryDirectory() as t:
        t = t.replace(os.sep, '/'); os.mkdir(t + '/b'); open(t + '/s', 'w', newline='').write(gsc)
        def go(text):
            open(t + '/b/gamescope', 'w', newline='').write('#!/bin/sh\necho %s\n' % text); os.chmod(t + '/b/gamescope', 0o755)
            r = subprocess.run(['sh', '-c', 'cd "$0" && PATH="$PWD/b:$PATH" Q2GSDIR="$PWD/d" sh ./s "$PWD/link" && ./link', t], capture_output=True, text=True); assert r.returncode == 0, r.stderr
            return r.stdout.strip()
        assert go('one') == 'one'; m1 = os.stat(t + '/d/gamescope').st_mtime_ns; assert go('one') == 'one' and os.stat(t + '/d/gamescope').st_mtime_ns == m1, 'not copied again'
        assert go('two') == 'two' and os.listdir(t + '/d') == ['gamescope']
        shutil.rmtree(t + '/d'); open(t + '/d', 'w').close(); assert go('three') == 'three' and not os.path.islink(t + '/link'), 'no room: in memory as before'
    print('ok: gamescope copy')
assert init.count('/sys/class/bdi/btrfs-*/read_ahead_kb') == 1 and init.index('/sys/class/bdi/btrfs-') < init.index('env _Q=1 $GLENV Xvfb :0'), 'read-ahead is set before the desktop, Steam and SteamVR start'

# desk-458: SteamVR's and Steam's files are read in while the desktop starts
pre = init.split("<<'Q2PRELOAD_EOF'\n", 1)[1].split('\nQ2PRELOAD_EOF\n', 1)[0]; g = {'__name__': 'x'}; exec(pre, g)
with tempfile.TemporaryDirectory() as t:
    ST = '/home/steamos/.local/share/Steam/'
    def maps(pid, *paths):
        os.mkdir(os.path.join(t, str(pid)))
        with open(os.path.join(t, str(pid), 'maps'), 'w', newline='') as f:
            f.write('7f00-7f01 rw-p 00000000 00:00 0 \n7f01-7f02 rw-p 00000000 00:00 0                  [heap]\n')
            for p in paths: f.write('7f02-7f03 r-xp 00000000 00:1e 4242                       %s\n' % p)
    maps(10, ST + 'steamrtarm64/steam', '/usr/lib/libc.so.6', ST + 'with a space.so', '/memfd:x (deleted)', '/dev/kgsl-3d0', '/opt/steamvr/bin/vrclient.so')
    maps(20, '/opt/steamvr/bin/vrserver', '/usr/lib/libc.so.6', '/usr/lib/libc.so.6', '/usr/lib/old.so (deleted)', '/tmp/q2x', ST + 'steamapps/common/Game/game.exe')
    maps(30, '/usr/bin/bash', '/usr/lib/libreadline.so'); os.mkdir(os.path.join(t, '40'))
    big = {ST + 'steamrtarm64/steam': 90}; g['size'] = lambda p: 0 if 'deleted' in p else big.get(p, 5)
    assert g['wanted'](t) == ['/opt/steamvr/bin/vrserver', '/usr/lib/libc.so.6', ST + 'steamrtarm64/steam', ST + 'with a space.so', '/opt/steamvr/bin/vrclient.so'], g['wanted'](t)
    assert g['wanted'](t, 40) == ['/opt/steamvr/bin/vrserver', '/usr/lib/libc.so.6', ST + 'with a space.so', '/opt/steamvr/bin/vrclient.so'], 'never more than fits'
line = init[init.index('PL=/var/lib/q2/preload\n'):]; line = line[:line.index(' ) &\n') + 5]
assert init.index('/sys/class/bdi/btrfs-') < init.index(line) < init.index('\n/usr/bin/q2fw >/dev/null'), 'before the firmware is copied, with the small read-ahead set'
assert re.search(r'Steam attached to SteamVR after .*sleep 30; nice -n 10 python3 /usr/bin/q2preload; exit 0', init)
# ... and Steam is not closed for a test that cannot succeed when SteamVR starts by itself
mode = init[init.index('MODE=$(cat /var/lib/q2/cefmode'):]; mode = mode[:mode.index('\necho "$MODE" > /var/lib/q2/cefmode') + 1]
if shutil.which('sh') and shutil.which('xargs') and shutil.which('nice'):
    with tempfile.TemporaryDirectory() as t:
        t = t.replace(os.sep, '/')
        def go(text, *a):
            open(t + '/s', 'w', newline='').write(text.replace('/var/lib/q2', '.').replace('/proc/cmdline', './cmdline').replace('/proc/uptime', './uptime'))
            r = subprocess.run(['sh', './s', *a], cwd=t, capture_output=True, text=True); assert not r.stderr, r.stderr; return r.stdout.strip()
        def test_runs(*a, have=(), cmdline=''):
            for f in ('cefmode', 'cefflags.ok9', 'noautostart', 'probe80.done'):
                if os.path.exists(t + '/' + f): os.remove(t + '/' + f)
            for f, v in dict(have).items(): open(t + '/' + f, 'w').write(v)
            open(t + '/cmdline', 'w').write(cmdline); return go(mode + '[ "$MODE" = gpu ] && [ ! -f /var/lib/q2/cefflags.ok9 ] && echo test || echo "$MODE"\n', *a)
        done = ('probe80.done', '')
        assert test_runs() == 'cpu' and test_runs(have=[done, ('cefmode', 'gpu')]) == 'cpu', 'new install; a test that was cut short'
        assert test_runs(have=[done, ('cefmode', 'cpu')]) == 'cpu' and test_runs(have=[done, ('cefmode', 'gpu'), ('cefflags.ok9', 'x')]) == 'gpu', 'as before'
        assert test_runs('start', have=[done, ('cefmode', 'gpu')]) == 'cpu' and test_runs('gpu', have=[done]) == test_runs('toggle', have=[done, ('cefmode', 'cpu')]) == test_runs('reprobe', have=[done]) == 'test', 'by hand'
        assert test_runs(have=[('noautostart', '')]) == test_runs(cmdline='a q2_vrauto=0') == test_runs(cmdline='q2_cefgpu=1 b') == 'test', 'no VR, or asked for'
        open(t + '/uptime', 'w').write('12.34 1\n'); L = 'L() { echo "$*"; }\n'
        assert go(L + line + 'wait\n') == '', 'no list yet'
        for n in 'one', 'a b': open(t + '/' + n, 'w').write(n)
        open(t + '/preload', 'w', newline='').write('./one\n./gone\n./a b\n'); assert go(L + line + 'wait\n') == 'preload: read 3 files, done 12 s after the start'
        open(t + '/nopreload', 'w').close(); assert go(L + line + 'wait\n') == ''
print('ok: SteamVR and Steam are read in early, no graphics test in VR')

for unit in ('q2shmclean', 'q2klog', 'q2leptonlog', 'q2vraffinity', 'q2pcvr run'):
    assert re.search(r'ExecStart=.*/usr/bin/%s.*\nCPUAffinity=0-3\n' % unit, init), unit + ': not on the small cores'
assert 'taskset -c 0-7 /usr/bin/q2vrrelay' in init, 'the relay of Android games may use every core'
assert 'echo 0x3f || echo 0xfc' in init and 'AFFINITY_LIST=0x7c' not in init, 'games may use the fastest core'
print('ok: small cores')

# desk-450: logs of real-time programs in memory, copies on the flash
q = init.split('cat /dev/kmsg > $D/kmsg-current.log &')[0]; b = q[q.rindex('\nfor n in metapose ctlinput kmsd; do') + 1:]; assert b.endswith('\ndone\n'), 'q2klog makes the links first'
assert 'After=local-fs.target' in init.split('/q2-klog.service <<')[1][:300], 'when /var/log is mounted'
k = init[init.index('  [ -f /run/q2kmsd.txt ] &&'):]; k1 = k[:k.index('\n') + 1]; k = k[k.index('  for f in metapose ctlinput; do'):]; k2 = k[:k.index('\n  done\n') + 8]
if os.name == 'posix':
    import subprocess
    with tempfile.TemporaryDirectory() as t:
        L = t + '/var/log/q2/'; os.makedirs(L); os.mkdir(t + '/run'); sh = lambda c: subprocess.run(['sh', '-c', 'NR=%s; D=%s\n%s' % (t, L, c.replace('/run/', t + '/run/'))], check=False)
        open(L + 'metapose.txt', 'w').write('old boot'); sh(b); sh(b)
        assert open(L + 'metapose-copy.txt').read() == 'old boot' and all(os.path.islink(L + n + '.txt') for n in ('metapose', 'ctlinput', 'kmsd'))
        with open(L + 'metapose.txt', 'w') as f: f.write('newest state at 1\n' + 'x' * 1500000 + '\nend\n')      # a program writes through the link
        open(L + 'kmsd.txt', 'w').write('kmsd: 1'); size = os.path.getsize(t + '/run/q2metapose.txt'); before = os.stat(t + '/run/q2metapose.txt').st_blocks
        sh(k1 + k2); sh(k1 + k2); d = open(t + '/run/q2metapose.txt', 'rb').read()
        assert open(L + 'kmsd-copy.txt').read() == 'kmsd: 1' and open(L + 'metapose-copy.txt').read().endswith('x\nend\n') and os.path.getsize(L + 'metapose-copy.txt') == 200000
        assert len(d) == size and d.startswith(b'newest state at 1\n') and d.endswith(b'x\nend\n'), 'start, end and length stay'
        assert subprocess.run(['grep', '-q', 'newest state at', L + 'metapose.txt']).returncode == 0, 'the tracker script still finds its line'
        assert os.stat(t + '/run/q2metapose.txt').st_blocks < before, 'the memory of the middle is given back'
    print('ok: logs in memory')
    # the log receiver: every line arrives, the file with the newest lines is not written all the time but is there at the end
    import signal, socket, struct, time
    with tempfile.TemporaryDirectory() as t:
        p = subprocess.Popen([sys.executable, '-B', os.path.join(R, 'image/src/island/q2logd.py'), t + '/s', t + '/o'])
        for _ in range(100):
            if os.path.exists(t + '/s'): break
            time.sleep(.05)
        c = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM); time.sleep(.2); c.connect(t + '/s')
        for i in range(300): c.send(struct.pack('<BHII', 0, 7, 1, 5000000) + b'\x04tag\0line %d\0' % i)
        time.sleep(2.5); got = open(t + '/o').read().splitlines()
        assert len(got) == 300 and got[-1].endswith('I tag: line 299') and '.005 ' in got[0], got[-1:]
        assert not os.path.exists(t + '/o.tail'), 'not every 2 s'
        c.send(struct.pack('<BHII', 0, 7, 1, 0) + b'\x04tag\0last\0'); time.sleep(.2); p.send_signal(signal.SIGTERM); assert p.wait(5) == 0
        for n in ('o', 'o.tail'): got = open(t + '/' + n).read().splitlines(); assert len(got) == 301 and got[-1].endswith('last'), n
    print('ok: q2logd')
