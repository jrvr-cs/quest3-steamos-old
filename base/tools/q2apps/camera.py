#!/usr/bin/python3
import socket,datetime,fcntl,mmap,os,shutil,signal,struct,subprocess as sp,sys,time,errno,select
from contextlib import contextmanager
from pathlib import Path
import capture_bindings as cb

HOME=Path.home()
RUN=Path('/run/user/1000')
PHOTO=HOME/'Pictures'/'Quest'
VIDEO=HOME/'Videos'/'Quest'
FLAG=HOME/'.config'/'q2-hand-mode'
PANEL=Path('/dev/shm/q2warp')
CTL=Path('/dev/shm/q2ctl')
STOP=RUN/'q2-stop'
LOCK=RUN/'q2-record'
CAPTURE_SOCKET='/run/q2-capture.sock'
FFMPEG='ffmpeg'
_TIMEOUT_EXPIRED=sp.TimeoutExpired
FPS=15
STALE=1.0
POLL=.025
SOCKET_TIMEOUT=5.0
WRITE_TIMEOUT=2.0
REAP_TIMEOUT=1.5
TERM_TIMEOUT=.5
MAX_RECORD=1800
MIN_FREE=512*1024**2

def notify(text):
    sp.Popen(['timeout','5','notify-send','Quest Camera',text],stdout=sp.DEVNULL,stderr=sp.DEVNULL)   # waits for ever when no desktop answers

def active():
    with LOCK.open('a') as f:
        try: fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: return True
    return False

def launch(action):
    sp.Popen([sys.executable,__file__,action])

def stop_hint():
    return cb.chord_label(cb.load_bindings()['record'])+' to stop'

class _Stopped(Exception):
    pass

class _EncoderClosed(Exception):
    pass

class _EncoderTimeout(Exception):
    pass

@contextmanager
def _stop_guard():
    path=STOP.with_name(STOP.name+'.lock')
    with path.open('a+') as f:
        fcntl.flock(f,fcntl.LOCK_EX)
        try: yield
        finally:
            try: fcntl.flock(f,fcntl.LOCK_UN)
            except OSError: pass

def _read_state(f):
    try:
        f.seek(0)
        raw=f.read(128)
    except (OSError,ValueError): return None
    if isinstance(raw,bytes): raw=raw.decode('ascii','ignore')
    parts=raw.strip().split()
    if len(parts)>=2 and parts[1] in ('active','stopping','closing'):
        return parts[0],parts[1]
    return None

def _write_state(f, token, phase):
    f.seek(0)
    f.truncate(0)
    f.write('%s %s\n'%(token,phase))
    f.flush()

def _stop_stamp():
    try:
        st=STOP.stat()
        return (st.st_ino,st.st_mtime_ns,st.st_ctime_ns,st.st_size)
    except FileNotFoundError: return None
    except OSError: return ('error',)

def _acquire_or_request_stop():
    """Start a recording, or deliver STOP to the active one.

    The stop guard serializes state changes across camera processes. A new
    recording clears only a STOP file that was already stale before this
    process began, so a stop press arriving during startup cannot be lost.
    """
    with _stop_guard():
        before=_stop_stamp()
        f=LOCK.open('a+')
        if _try_flock(f):
            try:
                after=_stop_stamp()
                if before is not None and after==before:
                    STOP.unlink(missing_ok=True)
                token=os.urandom(8).hex()
                _write_state(f,token,'active')
            except BaseException:
                f.close()
                raise
            return f,token
        try:
            state=_read_state(f)
            phase=state[1] if state else None
            if phase in ('stopping','closing') or STOP.exists():
                notify('Already stopping recording')
                return None,None
            STOP.touch()
            if state is not None:
                try: _write_state(f,state[0],'stopping')
                except OSError: pass
            return None,None
        finally:
            f.close()

def _mark_closing(lock, token):
    with _stop_guard():
        try: _write_state(lock,token,'closing')
        except (OSError,ValueError): pass

def _output_path(directory,name,video):
    suffix='.mp4' if video else '.png'
    out=directory/(name+suffix)
    n=1
    while out.exists():
        out=directory/('%s-%d%s'%(name,n,suffix))
        n+=1
    return out

def _unlink_output(out):
    try: out.unlink(missing_ok=True)
    except OSError: pass

def _output_ok(out):
    try: return out.is_file() and out.stat().st_size>0
    except OSError: return False

def _close_stdin(proc):
    stream=getattr(proc,'stdin',None)
    if stream is None: return
    try:
        if not getattr(stream,'closed',False): stream.close()
    except (OSError,ValueError): pass

def _wait_proc(proc, timeout):
    try: return proc.wait(timeout=timeout)
    except _TIMEOUT_EXPIRED: return None
    except TypeError: return proc.wait()

def _reap_encoder(proc, graceful=True):
    """Always wait for the encoder, escalating terminate/kill on a hang."""
    if graceful:
        rc=_wait_proc(proc,REAP_TIMEOUT)
        if rc is not None: return rc
    try: proc.terminate()
    except (OSError,AttributeError): pass
    rc=_wait_proc(proc,TERM_TIMEOUT)
    if rc is not None: return rc
    try: proc.kill()
    except (OSError,AttributeError): pass
    rc=_wait_proc(proc,TERM_TIMEOUT)
    if rc is not None: return rc
    try: return proc.wait(timeout=max(1.0,TERM_TIMEOUT))
    except _TIMEOUT_EXPIRED: return proc.wait()
    except TypeError: return proc.wait()

def _write_all(fd, data, stop_check=None):
    view=memoryview(data)
    deadline=time.monotonic()+WRITE_TIMEOUT
    while view:
        if stop_check is not None and stop_check():
            raise _Stopped()
        remaining=deadline-time.monotonic()
        if remaining<=0:
            raise _EncoderTimeout('Encoder stopped reading input')
        try:
            wrote=os.write(fd,view)
        except (BlockingIOError,InterruptedError):
            wrote=0
        except OSError as exc:
            if exc.errno in (errno.EPIPE,errno.EBADF,errno.ECONNRESET):
                raise _EncoderClosed('Encoder closed input') from exc
            raise
        if wrote:
            view=view[wrote:]
            continue
        timeout=min(POLL,max(0.0,deadline-time.monotonic()))
        try:
            select.select([],[fd],[],timeout)
        except (OSError,ValueError):
            raise _EncoderClosed('Encoder closed input')

def _recv_exact(source,n,stop_check=None):
    data=bytearray(n)
    view=memoryview(data)
    deadline=time.monotonic()+SOCKET_TIMEOUT
    while view:
        if stop_check is not None and stop_check():
            raise _Stopped()
        remaining=deadline-time.monotonic()
        if remaining<=0:
            raise socket.timeout('timed out')
        source.settimeout(min(POLL,remaining))
        try:
            got=source.recv_into(view)
        except socket.timeout:
            if time.monotonic()>=deadline:
                raise socket.timeout('timed out')
            continue
        except InterruptedError:
            continue
        if not got:
            raise OSError('Capture server disconnected')
        view=view[got:]
    return data

def _get_frame(source,stop_check=None,request=b'V'):
    if stop_check is not None and stop_check():
        raise _Stopped()
    source.settimeout(SOCKET_TIMEOUT)
    source.sendall(request)
    w,h,p=struct.unpack('<III',_recv_exact(source,12,stop_check))
    if not (0<w<=1920 and 0<h<=1832 and w*4<=p<=8192):
        raise ValueError('Invalid frame')
    frame=_recv_exact(source,p*h,stop_check)
    if len(frame)!=p*h:
        raise OSError('Display disconnected')
    if p!=w*4:
        frame=b''.join(frame[i:i+w*4] for i in range(0,len(frame),p))
    return (w,h),frame

def _ffmpeg_args(video,size,out):
    args=[FFMPEG,'-nostdin','-loglevel','error','-f','rawvideo','-pix_fmt','bgra',
          '-s','%dx%d'%size,'-framerate',str(FPS),'-use_wallclock_as_timestamps','1','-i','pipe:0','-an']
    if video:
        args+=['-vf','scale=960:916:flags=fast_bilinear,setsar=1,transpose=clock,fps=15','-c:v','libx264',
               '-threads','3','-preset','ultrafast','-crf','23','-pix_fmt','yuv420p',
               '-movflags','+frag_keyframe+empty_moov','-g','30']
    else:
        args+=['-vf','transpose=clock,format=rgb24','-frames:v','1']
    return args+[str(out)]

def _reason(exc):
    return str(exc) or exc.__class__.__name__

def _capture_frames(video,directory,out,token=None,lock=None):
    def stopped():
        return video and STOP.exists()
    source=None
    proc=None
    try:
        source=socket.socket(socket.AF_UNIX)
        source.settimeout(SOCKET_TIMEOUT)
        source.connect(CAPTURE_SOCKET)
        try:
            size,frame=_get_frame(source,stopped if video else None,b'V' if video else b'F')
        except _Stopped:
            return
        args=_ffmpeg_args(video,size,out)
        try:
            proc=sp.Popen(args,stdin=sp.PIPE,bufsize=0)
        except TypeError:
            proc=sp.Popen(args,stdin=sp.PIPE)
        fd=proc.stdin.fileno()
        os.set_blocking(fd,False)
        start=time.monotonic()
        if video: notify('Recording | '+stop_hint())
        frames=0
        outcome='saved'
        reason=None
        abort=False
        try:
            while True:
                now=time.monotonic()
                if video and (STOP.exists() or now-start>=MAX_RECORD or shutil.disk_usage(directory).free<MIN_FREE):
                    break
                try:
                    _write_all(fd,frame,stopped if video else None)
                except _Stopped:
                    break
                except _EncoderTimeout as exc:
                    reason=exc
                    abort=True
                    break
                except _EncoderClosed as exc:
                    reason=exc
                    break
                frames+=1
                if not video: break
                try:
                    newsize,newframe=_get_frame(source,stopped)
                except _Stopped:
                    break
                except (OSError,ValueError,struct.error) as exc:
                    outcome='partial'
                    reason=exc
                    break
                if newsize!=size:
                    outcome='partial'
                    reason='frame size changed'
                    break
                frame=newframe
                # Budget capture and pipe writes together. Never queue catch-up frames.
                delay=1/FPS-(time.monotonic()-now)
                if delay>0: time.sleep(delay)
        except BaseException:
            if video: _mark_closing(lock,token)
            _close_stdin(proc)
            _reap_encoder(proc,graceful=False)
            proc=None
            _unlink_output(out)
            raise
        else:
            if video: _mark_closing(lock,token)
            _close_stdin(proc)
            rc=_reap_encoder(proc,graceful=not abort)
            proc=None
        if rc or not _output_ok(out) or (video and frames==0):
            _unlink_output(out)
            raise RuntimeError('Encoder failed')
        if not video or (outcome=='saved' and reason is None):
            notify('Saved '+out.name)
        else:
            notify('Saved partial %s (%s)'%(out.name,_reason(reason)))
    finally:
        if proc is not None:
            if video: _mark_closing(lock,token)
            _close_stdin(proc)
            _reap_encoder(proc,graceful=False)
            proc=None
            _unlink_output(out)
        if source is not None:
            try: source.close()
            except OSError: pass

def capture(video):
    directory=VIDEO if video else PHOTO
    directory.mkdir(parents=True,exist_ok=True)
    name=datetime.datetime.now().strftime('Quest-%Y%m%d-%H%M%S-%f')
    lock=None
    token=None
    if video:
        lock,token=_acquire_or_request_stop()
        if lock is None: return
    out=_output_path(directory,name,video)
    try:
        _capture_frames(video,directory,out,token,lock)
    finally:
        if lock is not None:
            try: _mark_closing(lock,token)
            except OSError: pass
            try: lock.close()
            except OSError: pass

def _try_flock(f):
    try:
        fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False

def read_sample(f):
    data=f.read(cb.SAMPLE_SIZE)
    if len(data)!=cb.SAMPLE_SIZE or data[0]&1:return None
    f.seek(0)
    if f.read(4)!=data[:4]:return None
    return cb.parse_sample(data)

def panel_action(ev):
    l,r=ev.left_new&3,ev.right_new&3
    if not (l or r) or 3 in (ev.left_buttons&3,ev.right_buttons&3):return None
    if r:
        if ev.right_grip:return None
        return {1:'select',2:'close'}.get(r)
    if l:
        if ev.left_grip:return {1:'Files',2:'Camera'}.get(l)
        return {1:'prev',2:'next'}.get(l)
    return None

def ask(action):
    (RUN/'quest-panel.tmp').write_text(action)
    (RUN/'quest-panel.tmp').replace(RUN/'quest-panel')

class Watcher:
    """One poll of the q2ctl seqlock buffer and one dispatched shortcut."""
    def __init__(self, ctl=None, config=None, launch=None, ask=None, visible=None, clock=time.monotonic, sleep=time.sleep, stale=STALE):
        self.ctl=Path(ctl) if ctl else CTL
        self.config=Path(config) if config else None
        self.launch=launch if launch is not None else globals()['launch']
        self.ask=ask if ask is not None else globals()['ask']
        self.visible=visible if visible is not None else (lambda:(RUN/'quest-visible').exists())
        self.clock=clock
        self.sleep=sleep
        self.detector=cb.Detector(cb.load_bindings(self.config),stale=stale,clock=clock)
        self._sig=object()
        self.reload()

    def reload(self):
        sig=cb.file_signature(self.config)
        if sig==self._sig:return
        self._sig=sig
        bindings=cb.load_bindings(self.config)
        if bindings!=self.detector.bindings:self.detector.set_bindings(bindings)

    def step(self, now=None):
        if now is None:now=self.clock()
        self.reload()
        try:
            with self.ctl.open('rb',buffering=0) as f:
                sample=read_sample(f)
        except (OSError,ValueError,OverflowError,struct.error):
            sample=None
        if sample is None:
            self.detector.reset()
            return None
        self.detector.expire(now)
        ev=self.detector.observe(sample,now)
        if ev.action in ('photo','record'):
            if self.visible():
                self.ask('close')
                self.sleep(.25)
            self.launch(ev.action)
            return ev.action
        action=panel_action(ev)
        if action and (action in ('Files','Camera') or self.visible()):
            self.ask(action)
            return action
        return None

def buttons():
    watcher=Watcher()
    while True:
        try:watcher.step(time.monotonic())
        except (OSError,ValueError,OverflowError,struct.error):
            watcher.detector.reset()
        finally:time.sleep(POLL)

def ui():
    import gi
    gi.require_version('Gtk','3.0')
    from gi.repository import Gtk,GLib,Gdk
    win=Gtk.Window(title='Quest Camera')
    win.set_default_size(600,440)
    win.connect('destroy',Gtk.main_quit)
    css=Gtk.CssProvider()
    css.load_from_data(b'window {background:#101923;color:#fff} button {background:#243746;color:#fff;border:none;border-radius:14px;padding:16px;font-size:18px} button:hover {background:#236ba5} #primary {background:#0969bf} label {font-size:16px}')
    Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(),css,600)
    box=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=12,margin=24)
    win.add(box)
    status=Gtk.Label()
    box.add(status)
    def button(title,fn):
        b=Gtk.Button(label=title)
        b.connect('clicked',lambda *_:fn())
        box.add(b)
        return b
    shot=button('',lambda:launch('photo'))
    shot.set_name('primary')
    record=button('',lambda:launch('record'))
    def browse(folder):
        folder.mkdir(parents=True,exist_ok=True)
        sp.Popen(['dolphin',str(folder)])
    button('Screenshots',lambda:browse(PHOTO))
    button('Recordings',lambda:browse(VIDEO))
    button('Files',lambda:browse(HOME))
    def tick():
        binds=cb.load_bindings()
        r=active()
        status.set_text('[REC]   Recording' if r else 'Quest Camera   /   Single eye   |   Silent video')
        shot.set_label('Screenshot     |     '+cb.chord_label(binds['photo']))
        record.set_label(('Stop recording' if r else 'Record video')+'     |     '+cb.chord_label(binds['record']))
        return True
    tick()
    GLib.timeout_add(500,tick)
    win.show_all()
    Gtk.main()

if __name__=='__main__':
    action=sys.argv[1] if len(sys.argv)>1 else 'ui'
    try:
        if action=='buttons':buttons()
        elif action in ('photo','record'):capture(action=='record')
        else:ui()
    except Exception as exc:
        notify(str(exc))
        raise
