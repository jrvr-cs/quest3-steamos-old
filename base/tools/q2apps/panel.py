import ctypes as c,math,struct,os,time,sys
from pathlib import Path
import cairo,socket,base64
import camera
from questui import Panel,W,H,DW,DH,runtime,rect,paint,icon
HERE=Path(__file__).resolve().parent
ICD='/opt/q2gpu/share/vulkan/icd.d/freedreno_icd.aarch64.json'
request=runtime/'quest-panel'
handpath=runtime/'q2-hands.json'
key=b'local.quest.tools'
u=c.c_uint64
ptr=c.c_void_p
integer=c.c_uint32
class Vec2(c.Structure):_fields_=[('x',c.c_float),('y',c.c_float)]
BARKEY=b'local.quest.bar'
BARWIDTH,BARDOWN,BARNEAR=.68,.62,.40  # in widths of the window, which SteamVR scales
STEAMBAR=(b'valve.steam.gamepadui.bar',b'valve.steam.gamepadui.floatingfooter')   # put away in Quest style
class Overlay:
    def __init__(self):
        self.lib=lib=c.CDLL('/opt/steamvr/bin/linuxarm64/libopenvr_api.so')
        err=c.c_int()
        lib.VR_InitInternal2(c.byref(err),2,None)
        if err.value:raise RuntimeError(('OpenVR init',err.value))
        lib.VR_GetGenericInterface.restype=ptr
        addr=lib.VR_GetGenericInterface(b'FnTable:IVROverlay_028',c.byref(err))
        if not addr or err.value:raise RuntimeError('No overlay interface 028')
        tbl=c.cast(addr,c.POINTER(ptr))
        def fn(i,ret,*args):return c.CFUNCTYPE(ret,*args)(tbl[i])
        self.fn=fn
        self.test_handle=None
        self.main=u()
        self.thumb=u()
        self.check(fn(67,integer,c.c_char_p,c.c_char_p,ptr,ptr)(key,b'Quest 2',c.byref(self.main),c.byref(self.thumb)))
        self.dashboard=fn(68,c.c_bool)
        self.selected=fn(69,c.c_bool,u)
        self.visible=lambda handle:self.dashboard() and self.selected(handle)
        self.show=fn(72,None,c.c_char_p)
        self.find=fn(0,integer,c.c_char_p,ptr)
        self.steam=b'valve.steam.gamepadui.main'
        self.hide=lambda _:hide() if self.visible(self.main) else None
        self.poll=fn(48,c.c_bool,u,ptr,integer)
        self.settex=fn(60,integer,u,ptr)
        self.vk=self.texture();self.slots={}
        self.bar=None;self.others={};self.looked=0;self.placed=0;self.wide=.67
        self.raw=fn(62,integer,u,ptr,integer,integer,integer)
        self.submit(self.thumb,icon())
        self.check(fn(22,integer,u,c.c_float)(self.main,1.64))
        self.check(fn(50,integer,u,integer)(self.main,1))
        self.check(fn(52,integer,u,ptr)(self.main,(c.c_float*2)(W,H)))
        self.check(fn(11,integer,u,integer,c.c_bool)(self.main,1<<21,True))   # cairo's colours are multiplied by alpha
        self.scale=fn(66,integer,u,ptr,ptr)
        addr=lib.VR_GetGenericInterface(b'FnTable:IVRApplications_007',c.byref(err))
        table=c.cast(addr,c.POINTER(ptr)) if addr and not err.value else None
        self.scene=c.CFUNCTYPE(integer)(table[29]) if table else lambda:0
        self.scene_state=c.CFUNCTYPE(c.c_int)(table[25]) if table else lambda:0
    def texture(self):
        # One permanent GPU image for the panel.  SetOverlayRaw drops the old picture before the new one is there, so the
        # panel vanished for a frame at every change.  Without Vulkan it still works, with that flicker.
        try:
            # The port's Vulkan layer: this GPU driver cannot share SteamVR's semaphores by itself and would crash.
            os.environ.update(VK_ICD_FILENAMES=ICD,Q2VR_LAYER='1',Q2VR_LOGDIR='1',Q2VR_STATUS='0',Q2VR_EXTTRACE='0',Q2VR_EXTLINEAR='0')
            c.CDLL('libvulkan.so.1',mode=c.RTLD_GLOBAL)
            lib=c.CDLL(str(HERE/'libq2tex.so'))
            lib.q2tex_init.argtypes=(integer,integer,integer,ptr);lib.q2tex_update.argtypes=(integer,ptr,integer)
            print('Panel picture: Vulkan image',flush=True)
            return lib
        except (OSError,AttributeError) as e:
            print('Panel picture: SetOverlayRaw,',e,flush=True);return None
    def check(self,rc):
        if rc:raise RuntimeError(('overlay error',rc))
    def submit(self,handle,surf):
        surf.flush()
        role=0 if handle is self.main else 1 if handle is self.bar else None
        if self.vk and role is not None:
            rc=0;entry=self.slots.get(role)
            if entry is None:
                data=(c.c_uint64*8)()   # VRVulkanTextureData_t
                rc=self.vk.q2tex_init(role,surf.get_width(),surf.get_height(),data)
                if not rc:
                    entry=(data,(c.c_uint64*2)(c.addressof(data),2))   # Texture_t: handle, TextureType_Vulkan, auto colours
                    self.slots[role]=entry
            if not rc:
                data,tex=entry
                rc=self.vk.q2tex_update(role,c.addressof(c.c_ubyte.from_buffer(surf.get_data())),surf.get_stride()) or self.settex(handle,tex)
                if not rc:return
            print('Panel picture: back to SetOverlayRaw,',rc,flush=True);self.vk=None
        data=bytearray(surf.get_data())
        data[0::4],data[2::4]=data[2::4],data[0::4]
        self.check(self.raw(handle,(c.c_ubyte*len(data)).from_buffer(data),surf.get_width(),surf.get_height(),4))
    # ---- the Quest bar: an overlay of our own, low in front of the window and tilted to the eyes
    def make_bar(self):
        if self.bar is not None:self.destroy_bar()
        fn=self.fn;bar=u()
        rc=fn(1,integer,c.c_char_p,c.c_char_p,ptr)(BARKEY,b'Quest bar',c.byref(bar))
        if rc:   # a leftover overlay with our key must be replaced, never duplicated
            old=u()
            if fn(0,integer,c.c_char_p,ptr)(BARKEY,c.byref(old))==0 and old.value:
                fn(44,integer,u)(old);fn(3,integer,u)(old)
            rc=fn(1,integer,c.c_char_p,c.c_char_p,ptr)(BARKEY,b'Quest bar',c.byref(bar))
        self.check(rc);self.bar=bar;self.placed=0;self.wide=.67
        self.check(fn(22,integer,u,c.c_float)(self.bar,.45))
        self.check(fn(50,integer,u,integer)(self.bar,1));self.check(fn(52,integer,u,ptr)(self.bar,(c.c_float*2)(DW,DH)))
        for flag in (1<<16,1<<21):self.check(fn(11,integer,u,integer,c.c_bool)(self.bar,flag,True))   # takes the laser; premultiplied
    def destroy_bar(self):
        """Remove the Quest bar (leaving Quest style): no hidden duplicate stays in SteamVR."""
        if self.bar is None:return
        h=self.bar;self.bar=None
        self.fn(44,integer,u)(h);self.fn(3,integer,u)(h)
        self.placed=0;self.wide=.67
    def restore_steam(self,opened=False):
        """Put Steam's own bar back after Quest style hid it, without restarting SteamVR."""
        self.looked=time.monotonic();self.others={k:self.handle(k) for k in STEAMBAR}
        for h in self.others.values():
            if h:
                self.fn(16,integer,u,c.c_float)(h,1.0)
                if opened and not self.fn(45,c.c_bool,u)(h):self.fn(43,integer,u)(h)
    def handle(self,name):
        h=u();return h.value if self.fn(0,integer,c.c_char_p,ptr)(name,c.byref(h))==0 else 0
    def place_bar(self):
        """Below the window that is open and nearer, leaning back 35 degrees."""
        fn=self.fn
        for h in (self.main.value,self.handle(self.steam)):
            if h and fn(45,c.c_bool,u)(h):break
        else:h=self.main.value   # closed: where it would be
        scale=Vec2();m=(c.c_float*12)()
        if fn(51,integer,u,ptr)(h,c.byref(scale)) or fn(46,integer,u,integer,Vec2,ptr)(h,1,Vec2(scale.x/2,scale.y/2),m):return False
        a=[list(m[4*i:4*i+4]) for i in range(3)]
        if h==self.main.value:
            size=math.sqrt(sum(a[i][0]**2 for i in range(3)))
            if not .05<size<.9:return False   # not opened yet: no real place (1.0), the bar would land far below
            self.wide=1.64*size
        k=self.wide;fn(22,integer,u,c.c_float)(self.bar,BARWIDTH*k)
        for j in range(3):   # rows into directions of length one
            n=math.sqrt(sum(a[i][j]**2 for i in range(3))) or 1
            for i in range(3):a[i][j]/=n
        t=math.radians(35);co,si=math.cos(t),math.sin(t);out=[]
        for i in range(3):
            x,y,z,p=a[i];out+=[x,y*co-z*si,y*si+z*co,p+k*(BARNEAR*z-BARDOWN*y)]
        return not fn(33,integer,u,integer,ptr)(self.bar,1,(c.c_float*12)(*out))
    def tidy(self,force=False):
        """Steam's own bar goes while the Quest one is there; restore_steam puts it back on a live switch."""
        if force or time.monotonic()-self.looked>2:self.looked=time.monotonic();self.others={k:self.handle(k) for k in STEAMBAR}
        for h in self.others.values():
            if h:
                self.fn(16,integer,u,c.c_float)(h,0.0)
                if self.fn(45,c.c_bool,u)(h):self.fn(44,integer,u)(h)
    def end_eye_test(self):
        if self.test_handle is not None:
            self.fn(44,integer,u)(self.test_handle)
            self.fn(3,integer,u)(self.test_handle)
            self.test_handle=None
    def eye_test(self):
        # IVROverlay_028 SideBySide_Parallel. Do not change the dashboard's own texture flags.
        self.end_eye_test()
        h=u()
        self.check(self.fn(1,integer,c.c_char_p,c.c_char_p,ptr)(b'local.quest.eyes',b'Eye order',c.byref(h)))
        self.test_handle=h
        try:
            self.check(self.fn(11,integer,u,integer,c.c_bool)(h,1<<10,True))
            self.check(self.fn(22,integer,u,c.c_float)(h,.46))
            pose=(c.c_float*12)(1,0,0,0, 0,1,0,0, 0,0,1,-1)
            self.check(self.fn(35,integer,u,integer,ptr)(h,0,pose))
            surf=cairo.ImageSurface(cairo.FORMAT_ARGB32,1024,512)
            g=cairo.Context(surf)
            for i,letter in enumerate(('L','R')):
                x=512*i
                rect(g,x+8,8,496,496,'172330',32)
                g.select_font_face('Noto Sans',0,1)
                g.set_font_size(196)
                paint(g,'edf5ff')
                g.move_to(x+256-g.text_extents(letter)[4]/2,300)
                g.show_text(letter)
                g.set_font_size(27)
                g.move_to(x+56,402)
                g.show_text('Close one eye at a time')
            self.submit(h,surf)
            self.check(self.fn(43,integer,u)(h))
            self.test_until=time.monotonic()+10
        except Exception:
            self.end_eye_test()
            raise
    def confirm(self):
        x,y=integer(),integer()
        time.sleep(.8);print("texture query",self.scale(self.main,c.byref(x),c.byref(y)),self.main.value,flush=True)
        print('Quest 2 texture',x.value,y.value,flush=True)
    def events(self,handle=None,height=H):
        buf=c.create_string_buffer(128)
        while self.poll(handle or self.main,buf,64):
            typ=struct.unpack_from('<I',buf)[0]
            if typ==700:sys.exit()
            if typ in (300,301):
                x,y=struct.unpack_from('<ff',buf,12)
                yield x,height-y,typ==301

class PanelView:
    """The live style state of the panel overlays.  Switching tears down one style's overlay and builds the other
    inside the running SteamVR session: no restart, game or capture process is touched."""
    def __init__(self,api,ui):
        self.api=api;self.ui=ui
        self.style=ui.style;self.quest=self.style=='quest'
        self.shown=False;self.hidden=False
    def alpha(self,value):
        self.api.fn(16,integer,u,c.c_float)(self.api.main,value)
    def start(self):
        if self.quest:
            self.api.make_bar();self.api.submit(self.api.bar,self.ui.draw_bar())
        print('Menu style:',self.style,flush=True)
        self.api.submit(self.api.main,self.ui.draw());self.api.confirm()
    def switch(self,opened,now):
        """Apply a changed ui.style to the running overlays; True when it changed."""
        style=self.ui.style
        if style==self.style:return False
        api,ui=self.api,self.ui
        self.style=style;self.quest=style=='quest'
        ui.shut=False;ui.away=False;ui.want=False;ui.focus=-1;ui.reset_bar()
        self.shown=False;self.hidden=False;self.alpha(1.0)
        if self.quest:
            api.make_bar();api.submit(api.bar,ui.draw_bar())
            api.tidy(force=True)
            if opened:api.show(key)
        else:
            api.destroy_bar();api.restore_steam(opened)
            if opened and api.handle(api.steam):api.show(api.steam)
        ui.changed.set()
        api.submit(api.main,ui.draw())
        print('Menu style:',self.style,flush=True)
        return True
    def update(self,opened,now):
        """Per-frame Quest bar placement and window alpha; Steam mode uses Steam's own dashboard."""
        if not self.quest:return
        api,ui=self.api,self.ui
        if opened and api.bar is not None:
            api.tidy()
            if not self.shown or now-api.placed>.25:
                api.placed=now
                if api.place_bar() and not self.shown:
                    api.fn(43,integer,u)(api.bar);self.shown=True
        elif self.shown:
            api.fn(44,integer,u)(api.bar);self.shown=False
            ui.shut=False;ui.bar[1]=-1
        if ui.shut!=self.hidden:
            self.hidden=ui.shut
            self.alpha(0.0 if self.hidden else 1.0)
    def close(self):
        if self.api.bar is not None:self.api.destroy_bar()

class Launch:
    """An APK on its way: says how far it is, and puts the menu away: when the game reaches SteamVR (with the
    menu open it loads 10 s longer) and once more when its picture is there."""
    def __init__(self,unit=Path('/sys/fs/cgroup/system.slice/q2-apk-game.service'),error=Path('/run/q2-apk-error')):
        self.unit,self.error=unit,error;self.began=self.told=0;self.name='';self.up=self.met=False
        self.ident=self.inode();self.old=0;self.since=0;self.source=None;self.ready_scene=0
    @staticmethod
    def identity(path):
        if not path:return None
        try:
            path=Path(path);st=path.stat()
            return (path,st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)
        except (OSError,TypeError):return None
    def failure(self):
        try:return self.error.read_text().strip()[-80:] if self.error.stat().st_mtime>=self.since else ''
        except OSError:return ''
    def same_game(self,path,scene):
        if not self.source or self.identity(path)!=self.source:return False
        if self.began:return not self.failure()
        return bool(scene and scene==self.ready_scene and self.ident is not None and self.inode()==self.ident)
    def start(self,name,now,scene,path=None):
        self.source=self.identity(path);self.ready_scene=0
        self.began=self.told=now;self.name=name[:28];self.up=self.met=False;self.old=scene;self.ident=self.inode();self.since=time.time()-.1
    def inode(self):
        try:
            st=self.unit.stat()
            return (st.st_dev,st.st_ino,st.st_ctime_ns)
        except OSError:return None
    def step(self,now,scene,running):
        """(close the menu, text or None).  scene: process of the game SteamVR shows, running: it has drawn something"""
        if now-self.told<.5:return False,None
        self.told=now
        if not self.began:   # started some other way than from this panel
            ident=self.inode();new=ident not in (None,self.ident);self.ident=ident
            if new:self.start('the app',now,scene);self.up=True
            return False,None
        took=int(now-self.began)
        text=self.failure()
        if text:self.began=0;self.ready_scene=0;self.source=None;return False,text
        ident=self.inode()
        if ident is not None and ident!=self.ident:self.up=True;self.ident=ident   # not the game that was open before
        if self.up and ident is None:self.began=0;self.ready_scene=0;self.source=None;return False,self.name+' closed before it was ready'
        if self.up and scene and scene!=self.old:
            if running:self.began=0;self.ready_scene=scene;return True,''
            if not self.met:self.met=True;return True,None
        if took>240 or not self.up and took>45:self.began=0;self.ready_scene=0;self.source=None;return False,self.name+' did not start'
        return False,'Starting %s, %d s'%(self.name,took//5*5)

def hide():
    # desk-438: ShowDashboard(NULL) closed the menu in older SteamVR; 2.17 only ever opens with it.  Its own dashboard page
    # closes on this message, sent the way that page's scripts do: the web socket of vrserver on this machine
    try:
        with socket.create_connection(('127.0.0.1', 27062), 1) as c:
            c.sendall(b'GET / HTTP/1.1\r\nHost: 127.0.0.1:27062\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\n'
                      b'Sec-WebSocket-Key: ' + base64.b64encode(os.urandom(16)) + b'\r\nOrigin: http://127.0.0.1:27062\r\n\r\n')
            a = c.recv(600)
            if b' 101 ' not in a: raise OSError('answer %r' % a[:40])
            m = b'mailbox_send vrwebui_dashboard {"type":"hide_dashboard_requested","reason":"q2vrdash"}'; k = os.urandom(4)
            c.sendall(bytes([0x81, 0x80 | len(m)]) + k + bytes(x ^ k[i % 4] for i, x in enumerate(m))); time.sleep(0.1)
    except OSError as e: print('Dashboard close failed',e,flush=True)

def show_steam(api,ui):
    ui.away=True;ui.bar[1]=-1;api.show(api.steam)   # the buttons are Steam's now, not the bar's

def main():
    api=Overlay();ui=Panel();ui.hide=lambda:api.hide(api.main)
    ui.eye_test=api.eye_test;ui.show_steam=lambda:show_steam(api,ui)
    game=Launch();world=None
    def resume(path):
        nonlocal again,first,closing
        if not game.same_game(path,api.scene()):return False
        again=0;first=False;closing=time.monotonic()+2
        hide()
        return True
    ui.resume=resume
    def launched(name,path=None):
        game.start(name,time.monotonic(),api.scene(),path)
    ui.launched=launched
    ui.focus=0;world_tried=False
    def load_world():
        nonlocal world,world_tried
        world_tried=True
        try:
            from loading import Loading
            world=Loading(api)
        except (ImportError,RuntimeError) as e:print('Loading world:',e,flush=True)
    if ui.style=='quest':load_world()
    view=PanelView(api,ui)
    view.start()   # a real page from the start: an empty one showed as a gap at the first opening
    oldvis=None;oldrec=None;minute=barminute=None;was_open=False;manual_until=0
    again=0;retry=0   # SteamVR ignores a request to open that comes while the menu is still closing
    first=view.quest;settled=0;began=time.monotonic()   # Steam puts its own page up when it joins, seconds after SteamVR started
    closing=closed=0
    clicked=selected=0   # one press of A can arrive both as a laser click and as the shortcut
    while Path('/tmp/q2vr/pid').exists():
        opened=api.dashboard()
        switched=view.switch(opened,time.monotonic())
        if switched:
            opened=api.dashboard()
            first=False;again=0
            if view.quest:
                if not world_tried:load_world()
                if opened:manual_until=time.monotonic()+3;again=3;retry=time.monotonic()+.7
            elif world and world.on:world.end()
        quest=view.quest
        visible=opened and api.selected(api.main)
        if api.test_handle is not None and (not visible or time.monotonic()>=api.test_until):
            api.end_eye_test();ui.message=''
            oldvis=None
        if opened and not was_open and time.monotonic()>manual_until:   # the first page: ours in Quest style, else Steam's
            if quest and not visible:api.show(key);again=3;retry=time.monotonic()+.7
            elif not quest and visible and api.handle(api.steam):
                api.show(api.steam)
                visible=False
            if not quest:api.restore_steam(True)   # Steam's own bar back after any Quest session
        view.update(opened,time.monotonic())
        was_open=opened
        close,text=game.step(time.monotonic(),api.scene(),api.scene_state()==3)
        if world and quest and bool(game.began)!=world.on:
            if world.on:
                world.end()
                if text and not opened:manual_until=time.monotonic()+3;api.show(key);again=3;retry=time.monotonic()+.7   # it did not start: say why
            else:
                world.begin()
                again=0;first=False;closing=time.monotonic()+5   # the menu makes room
        elif world and not quest and world.on:world.end()
        if text is not None and text!=ui.message:ui.message=text;ui.changed.set()
        if close:print('Game loads, menu closes' if game.began else 'Game ready',flush=True);again=0;first=False;closing=time.monotonic()+5
        if opened and closed<time.monotonic()<closing:closed=time.monotonic()+1.5;hide()   # Steam's page may be the open one
        if opened:manual_until=0
        if first:
            now=time.monotonic()
            if ui.away or now-began>90:first=False
            elif visible and api.handle(api.steam):settled=settled or now;first=now-settled<4
            elif not visible:
                settled=0
                if opened and not again and now>retry:again=1
        if visible or ui.away:again=0
        elif again and time.monotonic()>retry:
            again-=1;retry=time.monotonic()+.7;manual_until=time.monotonic()+3;api.show(key)
        if visible or not opened:ui.away=False
        ours=visible or (quest and opened and ui.shut and not ui.away)
        dirty=ours!=oldvis;bardirty=False
        if dirty:
            flag=runtime/'quest-visible'
            if ours:flag.touch()
            else:flag.unlink(missing_ok=True)
            oldvis=ours
            print("Dashboard active",ours,flush=True)
        for x,y,click in api.events():
            if click and time.monotonic()-selected<.35:continue
            if visible and api.test_handle is None:
                dirty|=ui.point(x,y,click)
                if click:clicked=time.monotonic()
        for x,y,click in (api.events(api.bar,DH) if quest and api.bar is not None and ui.style==view.style else ()):
            if click and time.monotonic()-selected<.35:continue
            if opened and api.test_handle is None:
                had=ui.focus;bardirty|=ui.point_bar(x,y,click);dirty|=click or had!=ui.focus
                if click:clicked=time.monotonic()
        try:action=request.read_text().strip();request.unlink()
        except OSError:action=''
        if api.test_handle is not None and action:
            if action=='close':
                api.end_eye_test();ui.message='';dirty=True
            action=''
        here=visible or (quest and opened and ui.shut and not ui.away)   # SteamVR no longer counts a closed window as ours, the bar is
        if action=='Hands':action='Display'   # its page went; the Headset page shows the hand tracking state
        if action:
            if action in ('Apps','Quick','Camera','Gallery','Files','Display'):
                manual_until=time.monotonic()+3;ui.activate(action);ui.focus=0;api.show(key);again=3;retry=time.monotonic()+.7
                print('Shown',action,api.visible(api.main),flush=True)
            elif action=='close':again=0;api.hide(api.main)
            elif action=='prev' and here:ui.move(-1)
            elif action=='next':
                if not here:api.show(key)
                else:ui.move(1)
            elif action=='select' and here and ui.chosen() is not None and time.monotonic()-clicked>=.35:
                selected=time.monotonic()
                a=ui.chosen()
                if a in ('photo','record'):api.hide(api.main);time.sleep(.25)
                ui.activate(a)
                if ui.focus<0 and ui.bar[1]<0:ui.focus=0
            dirty=True
        if visible and handpath.exists():
            if ui.hands(visible,handpath) and not visible:api.show(key)
            dirty|=visible and ui.hand is not None
        if ui.want:   # a page was chosen in the bar while Steam's was open
            ui.want=False
            if opened and not visible:manual_until=time.monotonic()+3;api.show(key)
        if quest and opened and api.bar is not None and ui.style==view.style:
            ui.awake.set()
            if dirty or bardirty or ui.bar[3] or ui.changed.is_set() or int(time.time()//60)!=barminute:barminute=int(time.time()//60);api.submit(api.bar,ui.draw_bar())
        if visible:
            ui.awake.set()
            rec=camera.active()
            now=int(time.time()//60)
            if dirty or rec!=oldrec or ui.changed.is_set() or ui.moving or (ui.said[1] and time.monotonic()-ui.said[1]>6) or now!=minute:
                ui.changed.clear();minute=now
                if ui.said[1] and time.monotonic()-ui.said[1]>6:ui.said=(ui.message,0)   # the note has had its time
                api.submit(api.main,ui.draw())
            oldrec=rec
        elif quest and opened:ui.changed.clear()
        else:ui.awake.clear()
        time.sleep(.004 if (visible and ui.moving) or (quest and opened and ui.bar[3]) else .03 if visible or (quest and opened) else .12)   # quick while something fades or grows
    view.close()
    api.end_eye_test()
    if world:world.end()
if __name__=='__main__':
    try:main()
    finally:(runtime/'quest-visible').unlink(missing_ok=True)
