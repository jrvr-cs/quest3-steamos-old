"""The Quest panel's pages in two styles: Quest (a window with a title strip, and a bar of its own) and Steam (Steam's colours, no bar:
Steam's own is there).

Everything is drawn here with cairo; nothing is copied from Meta.  panel.py shows the picture in SteamVR.
"""
import io,json,math,os,queue,re,shutil,struct,subprocess as sp,sys,tempfile,threading,time,zipfile
from pathlib import Path
import cairo
import camera
import capture_bindings as cb
W,H=1440,900
WIN=780                   # height of the pages; below them the title strip (Quest) or the page tabs (Steam)
X,CW=48,W-96              # the page's left edge and width
STRIP=812
DW,DH=1180,204            # the Quest bar's picture: names on top, then the bar
GAP=20
CARD=(CW-2*GAP)/3
runtime=Path('/run/user/1000')
STEAM=Path.home()/'.local/share/Steam'
STYLE_PATH=Path.home()/'.config'/'q2'/'uistyle'   # per-user live preference; legacy /var/lib/q2/uistyle is the fallback
LEGACY_STYLE=Path('/var/lib/q2/uistyle')
ENV=dict(os.environ)      # for the programs the panel starts, before panel.py adds its Vulkan settings
THEMES={'quest':dict(BG='28353e',TILE='3a4852',TILE2='51606b',LOW='07161f',BLUE='0a78f0',TEXT='f5f8fa',SOFT='bcc8cf',DIM='91a0a9'),
        'steam':dict(BG='0e141b',TILE='23262e',TILE2='3d4450',LOW='0b0f14',BLUE='1a9fff',TEXT='dcdedf',SOFT='b8bcbf',DIM='8b929a')}
RED,GREEN,AMBER='f0474c','35c26b','ffc24b'
COLOURS={'steam':'2196d6','store':'e08a12','Gallery':'9a68d8','Camera':'e0579a','Files':'18a5a0','Display':'33a866'}   # the bar's icons
FONT='Noto Sans'
ROOM_SETUP=Path(__file__).resolve().with_name('room_setup.py')
ROOM_CLI_TIMEOUT=8.0
ROOM_STATUS_TTL=30.0
ROOM_MAX_OUTPUT=65536
ROOM_ARM_UNSUPPORTED={'unsupported_platform','room_setup_arm_path_missing','room_setup_tool_unsupported_abi','openvr_runtime_unsupported_abi'}
ROOM_SAFETY=('Read-only Chaperone status; does not prove safe or match walls. No walls are assumed; '
             'not Meta Guardian or passthrough.')
TABS=(('Apps','App Library'),('Quick','Quick settings'),('Camera','Camera'),('Gallery','Gallery'),('Files','Files'),('Display','Settings'))
PICTURES=('.png','.jpg','.jpeg','.webp','.mp4','.mkv','.mov')
# file in /var/lib/q2, name, note, choices, value when there is no file.  settings.py (root) writes them.
SETTINGS=(('uistyle','Menu style','The menus and bar around you. Applies at once',(('quest','Quest'),('steam','Steam')),'quest'),
          ('ctlstyle','Controllers','How they look in your hands. Match follows the menu style',(('match','Match'),('quest','Quest'),('steam','Steam')),'match'),
          ('xrmode','Quest app mode','OpenXR for APKs from their next start. Match follows the menu style',(('match','Match'),('oculus','Oculus'),('steamvr','SteamVR')),'match'),
          ('apkscale','Quest app resolution','For APKs from their next start. Lower runs smoother',(('1.0','100 %'),('0.85','85 %'),('0.7','70 %')),'0.85'),
          ('vrscale','Game resolution','Lower runs smoother, higher looks sharper',(('1.0','100 %'),('0.85','85 %'),('0.7','70 %')),'1.0'),
          ('panelscale','Display sharpness','Size of the finished picture. 100 % costs the most speed',(('100','100 %'),('80','80 %'),('65','65 %')),'80' if Path('/run/q2-panel80').exists() else '65'),
          ('vrhz','Refresh rate','Higher moves smoother, lower helps heavy games. 120 runs at 90 where the screen has no 120',(('60','60 Hz'),('72','72 Hz'),('90','90 Hz'),('120','120 Hz')),'72'),
          ('ledlevel','Charging light','Brightness of the light on the headset',(('5','Dim'),('25','Medium'),('100','Bright'),('0','Off')),'5'))

def stat(file,default='?'):
    try:return Path(file).read_text().strip()
    except OSError:return default
def style_at(path):
    try:v=Path(path).read_text(encoding='utf-8').strip()
    except (OSError,UnicodeError):return None
    return v if v in THEMES else None
def read_style(path=None,legacy=None):
    """The saved menu style: per-user ~/.config/q2/uistyle first, then the older /var/lib/q2/uistyle, else quest."""
    path=STYLE_PATH if path is None else path
    legacy=LEGACY_STYLE if legacy is None else legacy
    return style_at(path) or style_at(legacy) or 'quest'
def save_style(style,path=None):
    """Write the style atomically in the user's ~/.config; failures raise OSError and leave the old file intact."""
    if style not in THEMES:raise ValueError('Unknown menu style')
    path=STYLE_PATH if path is None else Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix='.'+path.name+'.',suffix='.tmp',dir=str(path.parent))
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:
            f.write(style+'\n');f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    except BaseException:
        try:os.unlink(tmp)
        except OSError:pass
        raise
    try:
        d=os.open(str(path.parent),os.O_RDONLY)
        try:os.fsync(d)
        finally:os.close(d)
    except OSError:pass
    return path
def size(n):
    for unit in ('B','KB','MB'):
        if n<1000:return '%.0f %s'%(n,unit)
        n/=1000
    return '%.1f GB'%n
def temperature():
    t=stat('/sys/class/power_supply/battery/temp','')
    return '%.0f °C'%(int(t)/10) if t.lstrip('-').isdigit() else 'Unknown'
def mix(a,b,f):
    return ''.join('%02x'%round(int(a[i:i+2],16)*(1-f)+int(b[i:i+2],16)*f) for i in (0,2,4))
def paint(g,color,alpha=1):
    g.set_source_rgba(*(int(color[i:i+2],16)/255 for i in (0,2,4)),alpha)
def outline(g,x,y,w,h,r):
    r=min(r,w/2,h/2);g.new_sub_path()
    for i,(cx,cy) in enumerate([(x+w-r,y+r),(x+w-r,y+h-r),(x+r,y+h-r),(x+r,y+r)]):
        g.arc(cx,cy,r,(i-1)*math.pi/2,i*math.pi/2)
    g.close_path()
def box(g,x,y,w,h,color,r=17,alpha=1):
    paint(g,color,alpha);outline(g,x,y,w,h,r);g.fill()
rect=box
def icon():
    surf=cairo.ImageSurface(cairo.FORMAT_ARGB32,160,160);TILE=THEMES['quest']['TILE']
    g=cairo.Context(surf);rect(g,0,0,160,160,TILE,44)
    rect(g,24,46,112,68,'ffffff',28)
    for x in (56,104):rect(g,x-15,65,30,30,TILE,15)
    return surf
def png(args,data=None):
    """A picture through ffmpeg, as a cairo surface."""
    out=sp.run(['ffmpeg','-nostdin','-loglevel','error','-threads','1',*args,'-frames:v','1','-vcodec','png','-f','image2pipe','-'] if data is None else
               ['ffmpeg','-loglevel','error','-threads','1',*args,'-frames:v','1','-vcodec','png','-f','image2pipe','-'],input=data,stdout=sp.PIPE,timeout=6,check=True,env=ENV).stdout
    return cairo.ImageSurface.create_from_png(io.BytesIO(out))
def fill(w,h):return 'scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d'%(w,h,w,h)
def _one_line(value,limit=320):
    text=' '.join(str(value).split())
    return text if len(text)<=limit else text[:limit-1]+'…'
def _room_blockers(items):
    out=[]
    if isinstance(items,list):
        for item in items:
            if isinstance(item,dict):
                code=item.get('code') if isinstance(item.get('code'),str) else ''
                detail=item.get('detail') if isinstance(item.get('detail'),str) else ''
                if code or detail:out.append((code,detail))
            elif isinstance(item,str) and item:out.append(('',item))
    return out
def room_arm_state(status,error=None,stale=False):
    """ARM64 helper state: verified, unsupported or unverified. Never a safety claim."""
    if error or stale or not isinstance(status,dict):return 'unverified'
    codes={code for key in ('blockers','setup_blockers','launch_blockers') for code,_ in _room_blockers(status.get(key))}
    if status.get('supported') is not True:return 'unsupported'
    if codes & ROOM_ARM_UNSUPPORTED:return 'unsupported'
    if status.get('setup_available') is True:return 'verified'
    return 'unverified'
def _valid_room_status(data):
    if not isinstance(data,dict):return False
    if not all(isinstance(data.get(k),bool) for k in ('supported','calibrated','setup_available','launch_available')):return False
    return all(isinstance(data.get(k,[]),list) for k in ('blockers','setup_blockers','launch_blockers','warnings'))
def _valid_room_launch(data):
    if not isinstance(data,dict):return False
    return isinstance(data.get('ok'),bool) and isinstance(data.get('launched'),bool) and isinstance(data.get('blockers',[]),list)
def room_setup_cli(action,timeout=None):
    """Run room_setup.py in its own bounded process; the helper shuts down OpenVR, so never call it in-process."""
    if action not in ('status','launch'):
        return {'error':'invalid_action','detail':'Unknown Room Setup helper action %r'%action}
    limit=ROOM_CLI_TIMEOUT if timeout is None else timeout
    cmd=[sys.executable or 'python3','-B',str(ROOM_SETUP),action]
    try:
        proc=sp.run(cmd,stdin=sp.DEVNULL,stdout=sp.PIPE,stderr=sp.PIPE,timeout=limit,env=ENV,
                    text=True,encoding='utf-8',errors='replace')
    except sp.TimeoutExpired:
        return {'error':'timeout','detail':'Room Setup helper timed out after %g s'%limit}
    except (OSError,sp.SubprocessError,ValueError) as e:
        return {'error':'subprocess','detail':_one_line('Could not run Room Setup helper: %s'%e)}
    out=proc.stdout or ''
    if len(out)>ROOM_MAX_OUTPUT:
        return {'error':'output_too_large','detail':'Room Setup helper output exceeded %d bytes'%ROOM_MAX_OUTPUT}
    try:data=json.loads(out)
    except ValueError:
        err=_one_line((proc.stderr or '').strip(),180)
        return {'error':'invalid_response','detail':'Room Setup helper returned unreadable output'+((': '+err) if err else '')}
    if not isinstance(data,dict):
        return {'error':'invalid_response','detail':'Room Setup helper returned non-object JSON'}
    return {'error':None,'returncode':proc.returncode,'data':data}
def apk_icon(path):
    """The biggest square picture among an APK's resources: their names are often scrambled."""
    best=None
    with zipfile.ZipFile(path) as z:
        for i in z.infolist():
            if not i.filename.startswith('res/') or not i.filename.endswith('.png') or not 64<i.file_size<2<<20:continue
            with z.open(i) as f:head=f.read(24)
            if head[:8]!=b'\x89PNG\r\n\x1a\n':continue
            w,h=struct.unpack('>II',head[16:24])
            if w==h and 48<=w<=1024 and (best is None or w>best[0]):best=(w,i.filename)
        return z.read(best[1]) if best else None

class Panel:
    def __init__(self):
        self.folder=Path.home()
        self.page=0
        self.tab='Apps'
        self.message='';self.said=('',0)
        self.targets=[]
        self.focus=-1
        self.glow={}
        self.moving=False
        self.stamp=time.monotonic()
        self.preview=None
        self.hand=None
        self.lastpinch=False
        self.at=None
        self.listed=(-9,[])
        self.style=read_style()
        self.away=False       # Steam's page is open
        self.want=False       # a page was chosen: show the window
        self.shut=False       # the window was closed, the Quest bar stays
        self.reset_bar()      # the Quest bar's targets, focus, glow, moving, stamp
        self.volume=None;self.muted=False;self.wifi=None;self.mic=None
        self.cache={}
        self.asked={}
        self.capture={};self.capture_sig=object()
        self.room_lock=threading.Lock()
        self.room_status=None;self.room_status_error=None
        self.room_launch_result=None;self.room_launch_error=None
        self.room_checked=0.0;self.room_pending=None;self.room_confirm=False
        self.room_request=0;self.room_thread=None;self.room_entered=False
        self.awake=threading.Event()
        self.jobs=queue.Queue(maxsize=16)
        self.changed=threading.Event()
        threading.Thread(target=self.worker,daemon=True).start()
        threading.Thread(target=self.watch,daemon=True).start()
    def reset_bar(self):
        self.bar=[[],-1,{},False,time.monotonic()]   # the Quest bar's targets, focus, glow, moving, stamp
    # ---- SteamVR Room Setup: always a separate, bounded, on-demand helper process
    def room_snapshot(self):
        with self.room_lock:
            return {'status':self.room_status,'error':self.room_status_error,
                    'launch':self.room_launch_result,'launch_error':self.room_launch_error,
                    'checked':self.room_checked,'pending':self.room_pending,
                    'confirm':self.room_confirm,'request':self.room_request}
    def room_check(self):
        with self.room_lock:
            if self.room_pending is not None:return False
            self.room_request+=1;gen=self.room_request
            self.room_status=None;self.room_status_error=None
            self.room_launch_result=None;self.room_launch_error=None
            self.room_checked=0.0;self.room_confirm=False;self.room_pending='status'
        self.changed.set()
        self.room_thread=threading.Thread(target=self._room_work,args=(gen,'status'),daemon=True)
        self.room_thread.start()
        return True
    def room_ask_launch(self):
        with self.room_lock:
            fresh=(self.room_pending is None and isinstance(self.room_status,dict) and
                   self.room_status.get('launch_available') is True and
                   time.monotonic()-self.room_checked<=ROOM_STATUS_TTL)
            if self.room_pending is not None:
                self.room_confirm=False;self.message='Room Setup helper is still running'
            elif not fresh:
                self.room_confirm=False;self.message='Check Room Setup status before launching'
            else:
                self.room_confirm=True
            return self.room_confirm
    def room_cancel_launch(self):
        with self.room_lock:self.room_confirm=False
        self.message=''
        return True
    def room_start_launch(self):
        with self.room_lock:
            if self.room_pending is not None:
                self.message='Room Setup helper is still running';return False
            fresh=(self.room_confirm and isinstance(self.room_status,dict) and
                   self.room_status.get('launch_available') is True and
                   time.monotonic()-self.room_checked<=ROOM_STATUS_TTL)
            self.room_confirm=False
            if not fresh:
                self.message='Check Room Setup status again before launching';return False
            self.room_request+=1;gen=self.room_request
            self.room_pending='launch';self.room_status=None;self.room_status_error=None
            self.room_launch_result=None;self.room_launch_error=None;self.room_checked=0.0
        self.changed.set()
        self.room_thread=threading.Thread(target=self._room_work,args=(gen,'launch'),daemon=True)
        self.room_thread.start()
        return True
    def _room_work(self,gen,action):
        result=room_setup_cli(action)
        self._room_finish(gen,action,result)
    def _room_finish(self,gen,action,result):
        message=''
        with self.room_lock:
            if gen!=self.room_request:return
            self.room_pending=None
            if action=='status':
                if result.get('error'):
                    self.room_status=None
                    self.room_status_error=_one_line(result.get('detail') or 'Room Setup status failed',300)
                    message='Room Setup status unavailable'
                else:
                    data=result.get('data')
                    if not _valid_room_status(data):
                        self.room_status=None
                        self.room_status_error='Invalid Room Setup status response'
                        message='Room Setup status unavailable'
                    else:
                        self.room_status=data;self.room_status_error=None
                        self.room_checked=time.monotonic()
            else:
                if result.get('error'):
                    self.room_launch_result=None
                    self.room_launch_error=_one_line(result.get('detail') or 'Room Setup launch failed',300)
                    message='Room Setup launch failed'
                else:
                    data=result.get('data')
                    if not _valid_room_launch(data):
                        self.room_launch_result=None
                        self.room_launch_error='Invalid Room Setup launch response'
                        message='Room Setup launch failed'
                    else:
                        self.room_launch_result=data;self.room_launch_error=None
                        if data.get('ok') and data.get('launched'):
                            message='Room Setup launch requested (not verified)'
                        else:
                            message='Room Setup launch refused'
            if message:self.message=message
        self.changed.set()
    # ---- what the panel shows about the headset, read beside the drawing
    def run(self,*args):
        try:return sp.run(args,stdout=sp.PIPE,stderr=sp.DEVNULL,timeout=4,env=ENV).stdout.decode('utf8','replace')
        except (OSError,sp.SubprocessError):return ''
    def watch(self):
        while True:
            self.awake.wait()
            old=(self.volume,self.muted,self.wifi,self.mic)
            out=self.run('wpctl','get-volume','@DEFAULT_AUDIO_SINK@');m=re.search(r'([\d.]+)',out)
            if m:self.volume=min(1,float(m[1]));self.muted='MUTED' in out
            out=self.run('wpctl','get-volume','@DEFAULT_AUDIO_SOURCE@');self.mic='MUTED' not in out if 'Volume' in out else None
            wifi=None
            for l in self.run('nmcli','-t','-f','ACTIVE,SIGNAL,SSID','dev','wifi','list','--rescan','no').splitlines():
                if l.startswith('yes:'):
                    s,n=l[4:].split(':',1);wifi=(n.replace('\\:',':'),int(s) if s.isdigit() else 0)
            self.wifi=wifi
            if old!=(self.volume,self.muted,self.wifi,self.mic):self.changed.set()
            time.sleep(5)
    def set_volume(self,v):
        self.volume=min(1,max(0,round(v,2)));self.muted=False
        self.quiet('wpctl','set-mute','@DEFAULT_AUDIO_SINK@','0');self.quiet('wpctl','set-volume','@DEFAULT_AUDIO_SINK@','%.2f'%self.volume)
    def quiet(self,*args):
        threading.Thread(target=self.run,args=args,daemon=True).start()
    def apps(self):
        """[(name, kind, action, picture key)]"""
        if time.monotonic()-self.listed[0]<3:return self.listed[1]
        out=[]
        for f in sorted((STEAM/'steamapps').glob('appmanifest_*.acf')):
            t=stat(f,'');v=dict(re.findall(r'"(appid|name|StateFlags)"\s+"([^"]*)"',t))
            if not v.get('appid','').isdigit() or re.match(r'Lepton|Proton|Steam Linux Runtime|SteamVR|Steamworks',v.get('name','')):continue
            ready=v.get('StateFlags')=='4'
            out.append((v['name'],'Steam' if ready else 'Steam, not ready',('steam','rungameid/'+v['appid'],v['name']),('art',v['appid'])))
        for d in (Path.home()/'Downloads',Path.home()/'Applications'):
            try:found=sorted(p for p in d.iterdir() if p.suffix.lower()=='.apk' and p.is_file())
            except OSError:found=[]
            for p in found:out.append((p.stem,'Quest APK',('apk',p),('apk',p,p.stat().st_mtime)))
        out.sort(key=lambda a:a[0].casefold())
        out+=[('Steam library','Steam',('steam','open/games','Steam'),'steam'),('Steam store','Steam',('steam','store','Steam store'),'store'),
                    ('Camera','Quest 2','Camera','Camera'),('Gallery','Quest 2','Gallery','Gallery'),('Files','Quest 2','Files','Files'),
                    ('Quick settings','Quest 2','Quick','Quick'),('Settings','Quest 2','Display','Display')]
        self.listed=(time.monotonic(),out);return out
    # ---- capture bindings
    def camera_bindings(self):
        sig=cb.file_signature()
        if sig!=self.capture_sig:
            self.capture_sig=sig;self.capture=cb.load_bindings()
        return self.capture
    def bind_capture(self,action,key):
        try:new=cb.assign(self.camera_bindings(),action,key)
        except ValueError as e:self.message=str(e)[:58];return False
        try:cb.save_bindings(new)
        except OSError as e:self.message=('Could not save buttons: '+str(e))[:58];return False
        self.capture_sig=object()
        self.message='%s is now %s'%(cb.ACTION_NAMES[action],cb.chord_label(new[action]))
        return True
    # ---- actions
    def navigate(self,path):
        self.tab='Files';self.page=0;self.folder=path;self.preview=None;self.message=''
    def request(self,extra=''):
        """Hands the choices to settings.py (root); True when the file is there."""
        try:
            tmp=runtime/'q2-set.tmp';tmp.write_text(''.join('%s %s\n'%x for x in self.asked.items())+extra);tmp.replace(runtime/'q2-set');return True
        except OSError as e:self.message=('Could not pass on the choice: '+str(e))[:58];return False
    def set_style(self,style):
        """Switch the interface live; the preference is saved per user before it changes."""
        if style not in THEMES:self.message='Unknown menu style';return False
        if style==self.style:return True
        try:save_style(style)
        except (OSError,ValueError,UnicodeError) as e:
            self.message=('Could not save menu style: '+str(e))[:58];return False
        self.style=style
        self.shut=False;self.away=False;self.want=False
        self.room_confirm=False;self.room_entered=False
        self.focus=-1;self.glow={};self.targets=[];self.reset_bar()
        self.asked.pop('uistyle',None)
        self.message='Menu style: '+dict(SETTINGS[0][3])[style]
        self.changed.set()
        self.request('uistyle %s\n'%style)   # the same choice for the next start and for the page in SteamVR's settings
        return True
    def setting(self,key):
        if key=='uistyle':
            self.set_style('steam' if self.style=='quest' else 'quest');return
        if key=='restart':self.message='Restarting SteamVR...'
        else:
            choices,default=next(([v for v,_ in c],d) for k,_,_,c,d in SETTINGS if k==key)
            now=self.asked.get(key) or stat('/var/lib/q2/'+key,'') or default
            self.asked[key]=choices[(choices.index(now)+1)%len(choices) if now in choices else 0]
            self.message=''
        tmp=runtime/'q2-set.tmp'
        tmp.write_text(''.join('%s %s\n'%x for x in self.asked.items())+('restart now\n' if key=='restart' else ''))
        tmp.replace(runtime/'q2-set')
    def start_apk(self,path):
        if hasattr(self,'resume') and self.resume(path):return
        if not (STEAM/'steamapps/common/Lepton/lepton').exists():self.message='Install Lepton Development in Steam first';return
        tmp=runtime/'q2-apk.tmp';tmp.write_text(str(path));tmp.replace(runtime/'q2-apk')
        self.message='Starting '+path.stem[:28]
        if hasattr(self,'launched'):self.launched(path.stem,path)
    def steam(self,url,name):
        sp.Popen(['steam','steam://'+url],env=ENV,stdout=sp.DEVNULL,stderr=sp.DEVNULL,start_new_session=True)
        self.message='Opening '+name[:40]
        if not url.startswith('rungameid') and hasattr(self,'show_steam'):self.show_steam()
    def activate(self,action):
        self.message='';self.said=('',0)
        if action=='eyes':
            try:self.eye_test();self.message='Check each eye separately. B ends the test.'
            except Exception as e:self.message='Eye test unavailable: '+str(e)[:38]
            return
        kind=action[0] if isinstance(action,tuple) else ''
        try:
            if kind=='room':
                if action[1]=='refresh':self.room_check()
                elif action[1]=='ask':self.room_ask_launch()
                elif action[1]=='confirm':self.room_start_launch()
                elif action[1]=='cancel':self.room_cancel_launch()
                return
            if kind=='set':self.setting(action[1]);return
            if kind=='bind':self.bind_capture(action[1],action[2]);return
            if kind=='volume':
                if action[1] is not None:self.set_volume((self.volume or 0)+action[1])
                elif self.at is not None:self.set_volume(self.at)
                return
            if kind=='steam':self.steam(*action[1:]);return
            if kind=='apk':self.start_apk(action[1]);return
            if action in ('shut','mini'):
                self.shut=True;self.focus=-1;self.room_confirm=False
                if action=='shut':self.tab='Apps';self.page=0;self.preview=None
                return
            if action=='mic':
                if self.mic is None:self.message='No microphone found';return
                self.mic=not self.mic;self.quiet('wpctl','set-mute','@DEFAULT_AUDIO_SOURCE@','0' if self.mic else '1');return
            if action=='mute':
                self.muted=not self.muted;self.quiet('wpctl','set-mute','@DEFAULT_AUDIO_SINK@','1' if self.muted else '0');return
            self.focus=-1
            if kind=='preview':action=action[1]
            if isinstance(action,Path):
                if action.is_dir():self.navigate(action)
                elif action.suffix.lower() in PICTURES:
                    self.preview=png(['-i',str(action),'-vf','scale=1200:590:force_original_aspect_ratio=decrease'])
                    self.caption=action.name[:60]
                elif action.suffix.lower()=='.apk':self.start_apk(action)
                else:self.message=action.name[:44]+'   '+size(action.stat().st_size)
            elif action in ('Apps','Camera','Gallery','Files','Display','Quick','bindings','bindings_back'):
                self.tab='Camera' if action in ('bindings','bindings_back') else action
                self.page=1 if action=='bindings' else 0
                self.room_confirm=False;self.room_entered=False
                self.message='';self.preview=None;self.shut=False;self.want=True
            elif action in ('photo','record'):
                camera.launch(action)
                self.message='Saving screenshot' if action=='photo' else 'Updating recording'
            elif action=='back':
                if self.preview:self.preview=None;self.message=''
                else:self.navigate(self.folder.parent)
            elif action=='next':
                self.page=min(1,self.page+1) if self.tab=='Camera' else min(2,self.page+1) if self.tab=='Display' else self.page+1
                if self.tab=='Display' and self.page!=2:self.room_confirm=False;self.room_entered=False
            elif action=='prev':
                self.page=max(0,self.page-1)
                if self.tab=='Display' and self.page!=2:self.room_confirm=False;self.room_entered=False
            elif action=='desktop':
                sp.Popen(['dolphin',str(self.folder)],env=ENV)
                self.message='Opened in Dolphin on desktop'
            elif action=='steam' and hasattr(self,'show_steam'):self.show_steam()
        except Exception as e:self.message=str(e)[:58]
    # ---- pictures
    def media(self):
        items=[]
        for d in (camera.PHOTO,camera.VIDEO):
            try:
                for p in d.iterdir():
                    if p.suffix.lower() in ('.png','.mp4','.mkv','.jpg') and not p.is_symlink() and p.is_file():
                        st=p.stat()
                        if st.st_size:items.append((st.st_mtime,p))
            except OSError:pass
        return sorted(items,reverse=True)
    def picture(self,k):
        """The picture for a key, or None while it is being made."""
        if k not in self.cache:
            if len(self.cache)>=32:self.cache.pop(next(iter(self.cache)))
            if self.jobs.full():return None
            self.cache[k]=None
            self.jobs.put_nowait(k)
        return self.cache[k]
    def worker(self):
        while True:
            k=self.jobs.get()
            try:
                if k not in self.cache:continue
                if k[0]=='art':
                    d=STEAM/'appcache/librarycache'/k[1]
                    f=next((p for n in ('header.jpg','library_header.jpg','library_hero.jpg') for p in [d/n,*d.glob('*/'+n)] if p.is_file()),None)
                    if not f:continue
                    img=png(['-i',str(f),'-vf',fill(480,270)])
                elif k[0]=='apk':
                    data=apk_icon(k[1])
                    if not data:continue
                    img=png(['-f','png_pipe','-i','-','-vf',fill(192,192)],data)
                else:img=png(['-i',str(k[1]),'-vf',fill(480,270)])
                if k in self.cache:self.cache[k]=img;self.changed.set()
            except Exception as e:print('picture',k,e,flush=True)
    # ---- drawing
    def draw(self):return self.paint(False)
    def draw_bar(self):
        keep=[self.targets,self.focus,self.glow,self.moving,self.stamp]
        self.targets,self.focus,self.glow,self.moving,self.stamp=self.bar
        try:return self.paint(True)
        finally:
            self.bar=[self.targets,self.focus,self.glow,self.moving,self.stamp]
            self.targets,self.focus,self.glow,self.moving,self.stamp=keep
    def paint(self,bar):
        quest=self.style=='quest'
        BG,TILE,TILE2,LOW,BLUE,TEXT,SOFT,DIM=(THEMES[self.style][k] for k in ('BG','TILE','TILE2','LOW','BLUE','TEXT','SOFT','DIM'))
        def shape(g,x,y,w,h,r):outline(g,x,y,w,h,r if quest else min(r,4))
        def rect(g,x,y,w,h,color,r=17,alpha=1):box(g,x,y,w,h,color,r if quest else min(r,4),alpha)
        now=time.monotonic();step=min(.1,now-self.stamp);self.stamp=now
        self.targets=[];self.moving=False
        lit={}
        surf=cairo.ImageSurface(cairo.FORMAT_ARGB32,*((DW,DH) if bar else (W,H)))
        g=cairo.Context(surf)
        def face(size,weight=0):
            g.select_font_face(FONT+(' Medium' if weight==1 else ''),0,int(weight==2));g.set_font_size(size)
        def label(x,y,s,size=26,col=TEXT,weight=0,limit=0,align=0):   # align: 0 left, .5 centre, 1 right
            s=str(s).encode('utf8','replace').decode();face(size,weight)
            if limit and g.text_extents(s)[4]>limit:
                while s and g.text_extents(s+'…')[4]>limit:s=s[:-1]
                s+='…'
            w=g.text_extents(s)[4]
            paint(g,col);g.move_to(x-w*align,y);g.show_text(s)
            return w
        def hit(x,y,w,h,a):
            """Registers a target and returns how lit it is, 0 to 1."""
            on=len(self.targets)==self.focus
            self.targets.append((x,y,w,h,a))
            k=('bar' if bar else self.tab,str(a),int(x),int(y));f=self.glow.get(k,0)
            f=min(1,f+step/.10) if on else max(0,f-step/.16)
            if f:lit[k]=f
            if f!=(1 if on else 0):self.moving=True
            return f*f*(3-2*f)
        def tile(x,y,w,h,f,color=TILE,r=22,grow=5):   # grows a little and gets an outline when lit
            e=grow*f;rect(g,x-e,y-e,w+2*e,h+2*e,mix(color,'ffffff',.10*f),r+e)
            if f:paint(g,'ffffff',.9*f);g.set_line_width(3);shape(g,x-e,y-e,w+2*e,h+2*e,r+e);g.stroke()
        def button(x,y,w,h,name,a,color=TILE,size=23):
            f=hit(x,y,w,h,a);tile(x,y,w,h,f,color,h/2,3)
            label(x+w/2,y+h/2+round(size*.35),name,size,TEXT,1,w-24,.5)
        def stroke(col,width,*pts):
            paint(g,col);g.set_line_width(width);g.set_line_cap(1);g.set_line_join(1)
            g.move_to(*pts[0])
            for p in pts[1:]:g.line_to(*p)
            g.stroke()
        def circle(x,y,r,col,width=0,a=0,b=math.tau):
            paint(g,col);g.new_sub_path();g.arc(x,y,r,a,b)
            if width:g.set_line_width(width);g.set_line_cap(1);g.stroke()
            else:g.fill()
        def glyph(kind,x,y,col,back,k=1):   # 32 x 32 at k = 1, centred on x, y
            g.save();g.translate(x,y);g.scale(k,k)
            if kind=='Camera':
                rect(g,-16,-9,32,22,col,6);rect(g,-7,-14,14,8,col,3);circle(0,2,7,back);circle(0,2,4,col)
            elif kind=='Gallery':
                rect(g,-16,-13,32,26,col,6);stroke(back,3,(-11,7),(-3,-2),(2,3),(6,-1),(11,6));circle(6,-6,2.8,back)
            elif kind=='Files':
                rect(g,-16,-12,16,11,col,4);rect(g,-16,-8,32,21,col,5)
            elif kind=='Display':   # a cog
                g.save()
                for _ in range(8):rect(g,-3.6,-16,7.2,9,col,2);g.rotate(math.pi/4)
                g.restore();circle(0,0,11.5,col);circle(0,0,4.8,back)
            elif kind=='Apps':
                for i in range(9):rect(g,-14+11*(i%3),-14+11*(i//3),7,7,col,2.4)
            elif kind=='Quick':
                for y0,x0 in ((-7,6),(7,-6)):stroke(col,3.4,(-14,y0),(14,y0));circle(x0,y0,5.6,col);circle(x0,y0,2.4,back)
            elif kind=='store':
                rect(g,-13,-6,26,20,col,5);circle(0,-6,6.5,col,3.2,math.pi,math.tau)
            elif kind=='steam':
                rect(g,-16,-11,32,22,col,11);stroke(back,3,(-11,0),(-4,0));stroke(back,3,(-7.5,-3.5),(-7.5,3.5));circle(6,2.6,2.4,back);circle(10.5,-2.6,2.4,back)
            elif kind=='file':
                rect(g,-11,-14,22,28,col,4)
                for i in range(3):stroke(back,2,(-6,-6+6*i),(6,-6+6*i))
            elif kind=='sound' or kind=='mute':
                g.move_to(-14,-5);g.line_to(-8,-5);g.line_to(0,-12);g.line_to(0,12);g.line_to(-8,5);g.line_to(-14,5);g.close_path();paint(g,col);g.fill()
                if kind=='mute':stroke(col,3,(6,-5),(15,5));stroke(col,3,(15,-5),(6,5))
                else:
                    for r in (7,13):circle(1,0,r,col,3,-.8,.8)
            elif kind=='eyes':
                circle(-8,0,7,col,3);circle(8,0,7,col,3)
            elif kind=='restart':
                circle(0,0,11,col,3.4,-.4,4.6);g.move_to(4,-17);g.line_to(4,-5);g.line_to(-5,-11);g.close_path();paint(g,col);g.fill()
            elif kind=='mic':
                rect(g,-5,-15,10,18,col,5);circle(0,-2,10,col,3,.25,math.pi-.25);stroke(col,3,(0,8),(0,14))
                if self.mic is not True:stroke(RED,3.4,(-12,-13),(12,13))
            elif kind=='style':
                rect(g,-15,-13,13,11,col,3);rect(g,1,-13,14,11,col,3);rect(g,-15,1,13,12,col,3);rect(g,1,1,14,12,col,3)
            elif kind=='record':circle(0,0,14,col,3);circle(0,0,8,RED)
            elif kind=='stop':circle(0,0,14,col,3);rect(g,-6,-6,12,12,RED,2)
            g.restore()
        def wave(x,y,signal,col):
            for i in range(3):circle(x,y+8,5+7*i,col if signal>25*i+5 else TILE2,3.4,-2.35,-.79)
            circle(x,y+8,2.2,col)
        def battery(x,y,level,charging,k=1):
            g.save();g.translate(x,y);g.scale(k,k)
            col=GREEN if charging else RED if level<=15 else TEXT
            paint(g,SOFT);g.set_line_width(2.4);shape(g,0,-9,36,18,5);g.stroke();rect(g,38,-4,3,8,SOFT,1.5)
            rect(g,3,-6,max(3,30*level/100),12,col,2.5);g.restore()
        def image(im,x,y,w,h,r):
            g.save();shape(g,x,y,w,h,r);g.clip();g.translate(x,y);g.scale(w/im.get_width(),h/im.get_height())
            g.set_source_surface(im,0,0);g.paint();g.restore()
        def card(x,y,w,item):
            h=w*9/16;when,p=item;f=hit(x,y,w,h+44,('preview',p))
            im=self.picture(('media',p,when));tile(x,y,w,h,f)
            e=5*f
            if im:
                image(im,x-e,y-e,w+2*e,h+2*e,22+e)
                if f:paint(g,'ffffff',.9*f);g.set_line_width(3);shape(g,x-e,y-e,w+2*e,h+2*e,22+e);g.stroke()
            else:glyph('Gallery',x+w/2,y+h/2,DIM,TILE)
            if p.suffix.lower() in ('.mp4','.mkv'):
                paint(g,'000000',.55);g.new_sub_path();g.arc(x+w/2,y+h/2,28,0,math.tau);g.fill();paint(g,'ffffff')
                g.move_to(x+w/2-8,y+h/2-13);g.line_to(x+w/2+14,y+h/2);g.line_to(x+w/2-8,y+h/2+13);g.close_path();g.fill()
            label(x+4,y+h+34,time.strftime('%b %d, %H:%M',time.localtime(when)),20,TEXT if f>.5 else SOFT,0,w)
        def title(s,note=''):
            w=label(X,86,s,38,TEXT,2)
            if note:label(X+w+20,85,note,22,DIM)
        def pager(count,per):
            if count<=per:return
            n=(count+per-1)//per
            if self.page:button(X,700,150,54,'Back','prev')
            if self.page<n-1:button(X+CW-150,700,150,54,'More','next')
            for i in range(n):circle(W/2+(i-(n-1)/2)*24,727,6 if i==self.page else 4.5,TEXT if i==self.page else TILE2)

        rec=camera.active()
        cap=stat('/sys/class/power_supply/battery/capacity','0');level=min(100,int(cap)) if cap.isdigit() else 0
        charging=stat('/sys/class/power_supply/battery/status','') in ('Charging','Full')
        if bar:
            y=56;h=DH-y-4;cy=y+h/2;box(g,0,y,DW,h,'14323a',30,.97)
            f=hit(14,y+14,176,h-28,'Quick');tile(14,y+14,176,h-28,f,'3c4c58' if self.tab!='Quick' or self.shut else TILE2,22,2)
            label(34,y+58,time.strftime('%H:%M'),30,TEXT,1);battery(34,y+88,level,charging,.95);wave(126,y+84,self.wifi[1] if self.wifi else 0,TEXT)
            if rec:circle(166,y+48,8,RED)
            pins=[(name,kind,a,pic) for name,kind,a,pic in self.apps() if isinstance(pic,tuple)][:2]
            icons=[('Steam',('steam','open/games','Steam'),'steam'),('Store',('steam','store','Steam store'),'store'),('Gallery','Gallery','Gallery'),('Camera','Camera','Camera'),('Files','Files','Files')]
            icons+=[(name,a,pic) for name,_,a,pic in pins]+[None,('Settings','Display','Display'),('App Library','Apps','Apps')]
            step=104;x=206+(DW-206-14-step*(len(icons)-1)-24)/2
            for it in icons:
                if it is None:stroke('3f5c64',2.5,(x+12,y+30),(x+12,DH-34));x+=24;continue
                name,a,pic=it;f=hit(x+4,y+18,96,h-36,a);e=4*f;on=not self.shut and a==self.tab;ix,iy,iw=x+8-e,cy-44-e,88+2*e
                if isinstance(pic,tuple):
                    im=self.picture(pic);box(g,ix,iy,iw,iw,TILE2,24)
                    if im:
                        k=iw/im.get_height();g.save();outline(g,ix,iy,iw,iw,24);g.clip();g.translate(ix+(iw-im.get_width()*k)/2,iy);g.scale(k,k)
                        g.set_source_surface(im,0,0);g.paint();g.restore()
                    else:label(x+52,cy+16,name[:1].upper(),46,TEXT,2,0,.5)
                else:
                    c=mix(COLOURS.get(pic,'3a525c'),'ffffff',.12*f);box(g,ix,iy,iw,iw,c,24);glyph(pic,x+52,cy,'ffffff',c,1.45+.08*f)
                if on:box(g,x+38,DH-20,28,6,'c9d6db',3)
                if f:
                    paint(g,'ffffff',.9*f);g.set_line_width(3);outline(g,ix,iy,iw,iw,24);g.stroke()
                if f>.5:
                    face(22,1);w=min(300,g.text_extents(name)[4]);tx=max(w/2+20,min(DW-w/2-20,x+52));box(g,tx-w/2-18,2,w+36,44,'f3f5f8',22);label(tx,31,name,22,'1c1e22',1,300,.5)
                x+=step
            self.glow=lit
            if self.focus>=len(self.targets):self.focus=-1
            surf.flush();return surf
        if quest:   # the window, darker strip below
            outline(g,0,0,W,H,40);g.clip();paint(g,BG);g.paint();paint(g,LOW);g.rectangle(0,STRIP,W,H-STRIP);g.fill();g.reset_clip()
        else:
            paint(g,BG);g.paint();paint(g,LOW);g.rectangle(0,STRIP,W,H-STRIP);g.fill()
        if self.preview:
            title('Gallery',getattr(self,'caption',''));im=self.preview;k=min(CW/im.get_width(),570/im.get_height())
            w,h=im.get_width()*k,im.get_height()*k
            image(im,X+(CW-w)/2,112+(570-h)/2,w,h,22)
            button(X,700,150,54,'Back','back')
        elif self.tab=='Apps':
            items=self.apps();title('App Library');per=8;tw=(CW-3*GAP)/4;th=tw*9/16
            self.page=min(self.page,(len(items)-1)//per)
            for i,(name,kind,a,pic) in enumerate(items[self.page*per:self.page*per+per]):
                x=X+i%4*(tw+GAP);y=124+i//4*(th+104);f=hit(x,y,tw,th+76,a);e=5*f;im=None
                if isinstance(pic,tuple):im=self.picture(pic)
                tile(x,y,tw,th,f,TILE)
                if im and pic[0]=='art':image(im,x-e,y-e,tw+2*e,th+2*e,22+e)
                elif im:image(im,x+tw/2-48,y+th/2-48,96,96,24)
                elif isinstance(pic,str):
                    glyph(pic,x+tw/2,y+th/2,TEXT,mix(TILE,'ffffff',.10*f),1.7+.15*f)
                else:label(x+tw/2,y+th/2+20,name[:1].upper(),60,TEXT,2,0,.5)
                if f and im:paint(g,'ffffff',.9*f);g.set_line_width(3);shape(g,x-e,y-e,tw+2*e,th+2*e,22+e);g.stroke()
                label(x+4,y+th+36,name,24,TEXT,1,tw-8);label(x+4,y+th+64,kind,19,DIM)
            pager(len(items),per)
        elif self.tab=='Quick':
            title('Quick settings',time.strftime('%A, %B %d').replace(' 0',' '))
            tw=(CW-2*GAP)/3;y=122
            rect(g,X,y,tw,104,TILE,30);battery(X+32,y+52,level,charging,1.5)
            label(X+112,y+50,cap+' %',29,TEXT,2);label(X+112,y+80,'Charging' if charging else 'Headset battery',20,SOFT)
            x=X+tw+GAP;w=2*tw+GAP;f=hit(x+100,y,w-250,104,('volume',None));v=self.volume or 0   # the thick bar is the button
            shape(g,x,y+14,w,76,38);g.save();g.clip();paint(g,TILE);g.paint();paint(g,DIM if self.muted else BLUE);g.rectangle(x,y,100+(w-250)*v,104);g.fill();g.restore()
            if f:paint(g,'ffffff',.9*f);g.set_line_width(3);shape(g,x,y+14,w,76,38);g.stroke()
            circle(x+100+(w-250)*v,y+52,27+3*f,'ffffff')
            f=hit(x+8,y+16,76,72,'mute');circle(x+48,y+52,31,'ffffff',3) if f>.3 else None;glyph('mute' if self.muted else 'sound',x+48,y+52,'ffffff',BLUE)
            f=hit(x+w-88,y+16,76,72,('volume',.1));c=TILE if v<.96 else BLUE;circle(x+w-48,y+52,31,mix(c,'ffffff',.25*f));stroke('ffffff',4,(x+w-60,y+52),(x+w-36,y+52));stroke('ffffff',4,(x+w-48,y+40),(x+w-48,y+64))
            y=250;h=210;style=dict(SETTINGS[0][3])[self.style]
            for i,(name,note,kind,a) in enumerate((('Wi-Fi',self.wifi[0] if self.wifi else 'Not connected','wifi',('steam','open/settings','Steam settings')),
                                                   ('Menu style',style,'style',('set','uistyle')),('Camera','Screenshots and videos','Camera','Camera'))):
                x=X+i*(tw+GAP);f=hit(x,y,tw,h,a);tile(x,y,tw,h,f,TILE,34)
                if kind=='wifi':wave(x+52,y+46,self.wifi[1] if self.wifi else 0,TEXT)
                else:glyph(kind,x+52,y+52,TEXT,mix(TILE,'ffffff',.10*f),1.15)
                label(x+30,y+148,name,34,TEXT,1,tw-50);label(x+30,y+180,note,21,SOFT,0,tw-50)
            y=490;n=6;tw=(CW-(n-1)*16)/n
            for i,(name,kind,a,on) in enumerate((('Microphone','mic','mic',self.mic),('Screenshot','Camera','photo',False),('Stop' if rec else 'Record','stop' if rec else 'record','record',rec),
                                              ('Eye test','eyes','eyes',False),('Restart SteamVR','restart',('set','restart'),False),('All settings','Display','Display',False))):
                x=X+i*(tw+16);c=BLUE if on else TILE;f=hit(x,y,tw,84,a);tile(x,y,tw,84,f,c,42,3);glyph(kind,x+tw/2,y+42,TEXT,mix(c,'ffffff',.10*f),1.1)
                label(x+tw/2,y+116,name,20,SOFT,0,tw,.5)
        elif self.tab=='Camera':
            binds=self.camera_bindings()
            if not self.page:
                title('Camera','One eye, videos have no sound')
                for i,(name,bind,a,kind) in enumerate((('Take screenshot',cb.chord_label(binds['photo']),'photo','Camera'),('Stop recording' if rec else 'Record video',cb.chord_label(binds['record']),'record','stop' if rec else 'record'))):
                    w=(CW-GAP)/2;x=X+i*(w+GAP);f=hit(x,120,w,164,a);tile(x,120,w,164,f,TILE,28)
                    circle(x+88,202,44,BLUE if not i else TILE2);glyph(kind,x+88,202,'ffffff',BLUE if not i else TILE2,1.35)
                    label(x+158,197,name,29,TEXT,2,w-180);label(x+158,233,bind,22,SOFT,0,w-180)
                label(X,344,'Recent',27,TEXT,2)
                items=self.media()[:3]
                for i,item in enumerate(items):card(X+i*(CARD+GAP),370,CARD,item)
                button(X,700,240,54,'Capture buttons','bindings')
                if items:button(X+260,700,240,54,'View gallery','Gallery')
                else:label(X,410,'Your screenshots and recordings will appear here.',24,SOFT)
            else:
                title('Capture buttons','Hold a grip, then press the second input')
                w=(CW-GAP)/2;bw=(w-12)/2
                for i,action in enumerate(cb.ACTIONS):
                    x=X+i*(w+GAP);rect(g,x,108,w,66,TILE,20)
                    label(x+24,140,cb.ACTION_NAMES[action],24,TEXT,1,w-48)
                    label(x+24,166,cb.chord_label(binds[action]),20,SOFT,0,w-48)
                    for j,chord in enumerate(cb.CHORDS):
                        bx=x+(j%2)*(bw+12);by=190+(j//2)*45
                        current=binds[action]==chord
                        button(bx,by,bw,38,cb.chord_label(chord),('bind',action,cb.chord_key(chord)),BLUE if current else TILE,18)
                label(X,548,'Oculus / Menu stay system buttons: a short press toggles the dashboard, a 1.2 s hold recenters.',20,SOFT,0,CW)
                label(X,576,'Trigger and buttons still reach SteamVR and games, so every capture chord is also seen by them.',20,SOFT,0,CW)
                label(X,604,'Left grip + X / Y stay reserved for Files and Camera. Changes apply immediately.',20,SOFT,0,CW)
                button(X,700,240,54,'Back','bindings_back')
        elif self.tab=='Gallery':
            items=self.media();self.page=min(self.page,max(0,(len(items)-1)//6));w=CARD*.94
            title('Gallery','%d item%s'%(len(items),'' if len(items)==1 else 's'))
            for i,item in enumerate(items[6*self.page:6*self.page+6]):card(X+i%3*(w+(CW-3*w)/2),116+i//3*290,w,item)
            if not items:label(X,160,'No screenshots or recordings yet.',24,SOFT)
            pager(len(items),6)
        elif self.tab=='Files':
            title('Files',str(self.folder))
            for i,(name,a) in enumerate((('Up','back'),('Home',Path.home()),('Downloads',Path.home()/'Downloads'),('Pictures',camera.PHOTO),('Videos',camera.VIDEO),('Desktop','desktop'))):
                button(X+i*(CW+12)/6,116,(CW+12)/6-12,54,name,a,BLUE if a==self.folder else TILE)
            try:entries=sorted((p for p in self.folder.iterdir() if not p.name.startswith('.') and not p.is_symlink() and (p.is_file() or p.is_dir())),key=lambda p:(not p.is_dir(),p.name.casefold()))
            except OSError:entries=[];self.message='Folder unavailable'
            per=6;self.page=min(self.page,max(0,(len(entries)-1)//per))
            for i,p in enumerate(entries[self.page*per:self.page*per+per]):
                y=192+82*i;f=hit(X,y,CW,72,p);tile(X,y,CW,72,f,TILE,20,3);d=p.is_dir()
                circle(X+44,y+36,24,TILE2);glyph('Files' if d else 'file',X+44,y+36,BLUE if d else SOFT,TILE2,.8)
                label(X+88,y+45,p.name,25,TEXT,1,CW-300)
                if d:stroke(DIM,3,(X+CW-38,y+27),(X+CW-29,y+36),(X+CW-38,y+45))
                else:
                    try:label(X+CW-28,y+45,size(p.stat().st_size),21,DIM,0,0,1)
                    except OSError:pass
            if not entries:label(X,240,'This folder is empty.',24,SOFT)
            pager(len(entries),per)
        else:
            self.page=min(self.page,2)
            if self.page!=2:
                self.room_entered=False;self.room_confirm=False
            elif not self.room_entered:
                self.room_entered=True
                snap=self.room_snapshot()
                if (snap['pending'] is None and snap['status'] is None and snap['error'] is None
                        and snap['launch'] is None and snap['launch_error'] is None):
                    self.room_check()
            title('Headset' if self.page==2 else 'Settings','SteamVR Room Setup' if self.page==2 else '')
            pager(3,1)
            if not self.page:
                for i,(key,name,note,choices,default) in enumerate(SETTINGS):
                    y=108+72*i;f=hit(X,y,CW,64,('set',key));tile(X,y,CW,64,f,TILE,22,3)
                    label(X+30,y+29,name,24,TEXT,1);label(X+30,y+53,note,19,SOFT)
                    v=self.style if key=='uistyle' else self.asked.get(key) or stat('/var/lib/q2/'+key,'') or default
                    rect(g,X+CW-210,y+9,184,46,mix(TILE2,BLUE,f),23);label(X+CW-118,y+40,dict(choices).get(v,v+(' Hz' if key=='vrhz' else ' %')),23,TEXT,1,160,.5)
                y=108+72*len(SETTINGS)
                button(X,y,270,52,'Restart SteamVR',('set','restart'));button(X+290,y,230,52,'Test eye order','eyes')
                if set(self.asked)-{'ledlevel','uistyle','xrmode','apkscale'}:label(X+548,y+34,'Restart SteamVR to apply',21,AMBER)
            elif self.page==1:
                pos=stat('/run/q2ipdpos');mode=hz='Unknown'
                for ln in stat('/var/log/q2/kmsd.txt').splitlines()[-180:]:
                    if 'vr display connected: ' in ln:mode=ln.split('connected: ')[1].split()[0]
                    if 'refresh rate ' in ln:hz=ln.split('refresh rate ')[1].split(' (')[0]
                y=112;rect(g,X,y,CW,222,TILE,26);label(X+30,y+44,'About this headset',25,TEXT,2)
                for i,(k,v) in enumerate(row for row in (('Picture drawn at',mode.replace('x',' x ')),('Refresh rate',hz),('Lens position',pos+'   '+{'1':'58','2':'63','3':'68'}.get(pos,'?')+' mm'),
                                          ('Free storage','%.1f GB'%(shutil.disk_usage(Path.home()).free/1e9)),('Hand tracking','Not available'),('Battery heat',temperature())) if row[1]!='Unknown'):
                    x=X+30+i%2*(CW/2);yy=y+92+i//2*44
                    label(x,yy,k,22,DIM);label(x+220,yy,v,22,TEXT,0,CW/2-260)
            else:
                snap=self.room_snapshot();pending=snap['pending'];status=snap['status']
                error=snap['error'];launch=snap['launch'];launch_error=snap['launch_error'];confirm=snap['confirm']
                fresh=(pending is None and isinstance(status,dict) and now-snap['checked']<=ROOM_STATUS_TTL)
                stale=isinstance(status,dict) and not fresh
                live=status if fresh else None
                arm=room_arm_state(live,error=error,stale=stale)
                arm_col=TEXT if arm=='verified' else AMBER if arm=='unsupported' else SOFT
                tool_text=('available' if live.get('setup_available') else 'unavailable') if fresh else 'unknown'
                launch_text=('available' if live.get('launch_available') else 'blocked') if fresh else 'unknown'
                if fresh:
                    scene=live.get('scene_active');pid=live.get('scene_process_id')
                    if scene is True:
                        st=live.get('scene_state_name') if isinstance(live.get('scene_state_name'),str) else 'active'
                        if st.startswith('EVRSceneApplicationState_'):st=st[len('EVRSceneApplicationState_'):]
                        scene_text='active (%s%s)'%(st,', pid %s'%pid if isinstance(pid,int) and not isinstance(pid,bool) else '')
                    elif scene is False:scene_text='none active'
                    else:scene_text='unknown'
                    cal=live.get('calibrated') is True
                    bounds=live.get('bounds_visible')
                    btxt='bounds visible' if bounds is True else 'bounds hidden' if bounds is False else 'bounds unknown'
                    if cal:chaperone_text='OK reported (read-only); '+btxt
                    else:
                        codes=[code for code,_ in _room_blockers(live.get('blockers')) if code]
                        chaperone_text='not accepted'+((' ('+codes[0]+')') if codes else '')+'; '+btxt
                    area=live.get('play_area')
                    if (isinstance(area,dict) and all(isinstance(area.get(k),(int,float)) and not isinstance(area.get(k),bool)
                                                     and math.isfinite(area.get(k)) for k in ('x','z'))):
                        area_text='%.1f x %.1f m reported (not walls)'%(area['x'],area['z'])
                    else:area_text='none accepted' if not cal else 'unknown'
                else:
                    scene_text=chaperone_text=area_text='unknown'
                if pending=='status':head='Checking status...'
                elif pending=='launch':head='Launching Room Setup...'
                elif launch_error:head='Launch failed'
                elif isinstance(launch,dict):
                    head='Launch requested (unverified)' if launch.get('ok') and launch.get('launched') else 'Launch refused'
                elif error:head='Status unavailable'
                elif stale:head='Status out of date'
                elif live is None:head='Status not checked'
                else:head='Status checked'
                bad=(bool(error) or bool(launch_error) or
                     (isinstance(launch,dict) and not (launch.get('ok') and launch.get('launched'))))
                head_col=AMBER if pending else RED if bad else SOFT
                ry=112;rect(g,X,ry,CW,192,TILE,26)
                label(X+30,ry+38,'SteamVR Room Setup',27,TEXT,2)
                label(X+30,ry+70,head,21,head_col,1,CW-60)
                label(X+30,ry+102,'ARM64: '+arm,22,arm_col,1,580)
                label(X+30,ry+134,'Room Setup tool: '+tool_text,21,SOFT,0,580)
                label(X+30,ry+166,'Launch: '+launch_text,21,SOFT,0,580)
                label(X+640,ry+102,'Scene: '+scene_text,21,AMBER if fresh and live.get('scene_active') is True else SOFT,0,660)
                label(X+640,ry+134,'Chaperone: '+chaperone_text,21,SOFT,0,660)
                label(X+640,ry+166,'Play area: '+area_text,21,SOFT,0,660)

                launch_blockers=_room_blockers(launch.get('blockers')) if isinstance(launch,dict) else []
                live_launch_blockers=_room_blockers(live.get('launch_blockers')) if fresh else []
                live_status_blockers=_room_blockers(live.get('blockers')) if fresh else []
                if pending=='status':
                    primary='Reading status in a separate bounded helper process.'
                    secondary='Read-only check; no launch is started.'
                elif pending=='launch':
                    primary='Calling the bounded launch helper.'
                    secondary='The helper rechecks the current scene before LaunchApplication.'
                elif launch_error:
                    primary='Launch helper failed: '+launch_error
                    secondary='No Room Setup launch was confirmed.'
                elif isinstance(launch,dict):
                    if launch.get('ok') and launch.get('launched'):
                        primary='SteamVR accepted the launch request; opening is unverified.'
                        warnings=launch.get('warnings') if isinstance(launch.get('warnings'),list) else []
                        secondary=_one_line(warnings[0],300) if warnings and isinstance(warnings[0],str) else 'The Room Setup window and saved calibration are not verified.'
                    else:
                        if launch_blockers:primary='Launch refused: '+(launch_blockers[0][1] or launch_blockers[0][0])
                        else:
                            errname=launch.get('error_name') if isinstance(launch.get('error_name'),str) else ''
                            primary='Launch refused: '+(errname or 'no launch was started')
                        secondary='The launch helper rechecks the active scene before every attempt.'
                elif error:
                    primary='Status check failed: '+error
                    secondary='Room Setup availability and ARM support are unverified.'
                elif stale:
                    primary='The last Room Setup status is older than %d s.'%int(ROOM_STATUS_TTL)
                    secondary='Press Check status to refresh before launching.'
                elif fresh:
                    if live_launch_blockers:
                        primary='Launch blocker: '+(live_launch_blockers[0][1] or live_launch_blockers[0][0])
                        extra=len(live_launch_blockers)-1
                        secondary=(live_launch_blockers[1][1] or live_launch_blockers[1][0]) if extra>0 else 'Status is read-only and does not guarantee a safe play area.'
                        if extra>1:secondary+=' (+%d more)'%(extra-1)
                    elif live_status_blockers:
                        primary='Status blocker: '+(live_status_blockers[0][1] or live_status_blockers[0][0])
                        extra=len(live_status_blockers)-1
                        secondary=('+%d more blocker(s)'%extra) if extra else live.get('launch_closes_game_note') if isinstance(live.get('launch_closes_game_note'),str) else 'Chaperone status is informational only.'
                    else:
                        primary='No blockers reported by the helper.'
                        note=live.get('launch_closes_game_note') if isinstance(live.get('launch_closes_game_note'),str) else ''
                        secondary=_one_line(note,300) if note else 'Launching Room Setup can exit the current scene application.'
                else:
                    primary='Room Setup status has not been checked.'
                    secondary='Press Check status to ask the helper.'
                ry=318;rect(g,X,ry,CW,150,TILE,26)
                label(X+30,ry+42,_one_line(primary,300),23,TEXT,1,CW-60)
                label(X+30,ry+82,_one_line(secondary,320),20,SOFT,0,CW-60)
                label(X+30,ry+124,ROOM_SAFETY,19,SOFT,0,CW-60)

                can_go=fresh and live.get('launch_available') is True
                if pending:hint='Wait for the helper to finish before another action.'
                elif confirm and can_go:hint='Confirm launch? The helper rechecks the active scene; it can exit the current scene app.'
                elif can_go:hint='Eligible but not started. Tap Launch Room Setup..., then confirm.'
                elif isinstance(launch,dict) or launch_error:hint='Check status again before any retry; launch is never automatic.'
                elif stale:hint='Status expired. Refresh before launching; no automatic retry.'
                else:hint='Launch is only offered when the helper reports launch_available.'
                ry=484;rect(g,X,ry,CW,96,TILE,26)
                label(X+30,ry+40,hint,23,TEXT if confirm and can_go else SOFT,1 if confirm and can_go else 0,CW-60)
                note=live.get('launch_closes_game_note') if fresh and isinstance(live.get('launch_closes_game_note'),str) else 'SteamVR LaunchApplication exits the current scene application before starting Room Setup.'
                label(X+30,ry+74,_one_line(note,340),19,DIM,0,CW-60)

                bty=604
                if pending is not None:
                    tile(X,bty,280,56,0,TILE,28,3)
                    label(X+140,bty+36,'Helper running...',22,DIM,1,250,.5)
                else:button(X,bty,280,56,'Check status',('room','refresh'))
                if pending is None and confirm and can_go:
                    button(X+300,bty,300,56,'Confirm launch',('room','confirm'),BLUE,23)
                    button(X+620,bty,200,56,'Cancel',('room','cancel'))
                elif pending is None and can_go:
                    button(X+300,bty,330,56,'Launch Room Setup...',('room','ask'),BLUE,23)
                else:
                    tile(X+300,bty,330,56,0,TILE,28,3)
                    label(X+465,bty+36,'Launch unavailable',22,DIM,1,300,.5)
        # what just happened, for six seconds
        if self.message!=self.said[0]:self.said=(self.message,now)
        if self.message and not self.preview and now-self.said[1]<6:
            face(23,1);w=min(1000,g.text_extents(self.message)[4]);rect(g,W/2-w/2-34,WIN-68,w+68,62,'f3f5f8',31);label(W/2,WIN-29,self.message,23,'1c1e22',1,1000,.5)
        cy=(STRIP+H)/2
        if quest:   # close, put away, and the window's name
            f=hit(28,STRIP+12,64,64,'shut');circle(60,cy,30,mix(LOW,'ffffff',.22*f));stroke(TEXT,3.4,(50,cy-10),(70,cy+10));stroke(TEXT,3.4,(70,cy-10),(50,cy+10))
            f=hit(108,STRIP+12,64,64,'mini');circle(140,cy,30,mix(LOW,'ffffff',.22*f));stroke(TEXT,3.4,(128,cy),(152,cy))
            label(W/2,cy+9,'Gallery' if self.preview else dict(TABS)[self.tab],25,TEXT,1,0,.5)
            if rec:circle(W-120,cy,8,RED);label(W-104,cy+8,'REC',20,TEXT,1)
        else:       # Steam has the time, battery and Wi-Fi in its own bar
            tw=(W-2*X+8)/len(TABS)
            for i,(t,name) in enumerate(TABS):
                x=X+i*tw;f=hit(x,STRIP+10,tw-8,H-STRIP-20,t);on=self.tab==t;c=mix(TILE if on else LOW,'ffffff',f);ink=mix(TEXT if on else SOFT,LOW,f)
                rect(g,x,STRIP+10,tw-8,H-STRIP-20,c,4);face(21,1);w=min(tw-70,g.text_extents(name)[4]);lx=x+(tw-8-w-38)/2;glyph(t,lx+12,cy,ink,c,.75);label(lx+38,cy+8,name,21,ink,1,tw-66)
        self.glow=lit
        if self.focus>=len(self.targets):self.focus=-1
        surf.flush();return surf
    # ---- pointing
    def move(self,d):
        """Focus to the next or previous target; the Quest bar follows the window."""
        n=0 if self.shut else len(self.targets);m=n+(len(self.bar[0]) if self.style=='quest' else 0)
        if not m:return
        i=n+self.bar[1] if self.bar[1]>=0 else self.focus if not self.shut else -1
        i=(i+d)%m if i>=0 else 0
        self.focus,self.bar[1]=(i,-1) if i<n else (-1,i-n)
    def chosen(self):
        t,f=(self.bar[0],self.bar[1]) if self.bar[1]>=0 else (self.targets,self.focus)
        return t[f][-1] if 0<=f<len(t) else None
    def point_bar(self,x,y,click):
        old=self.bar[1];self.focus=-1 if not self.shut else self.focus
        self.bar[1]=next((i for i,(a,b,w,h,_) in enumerate(self.bar[0]) if a<=x<a+w and b<=y<b+h),-1)
        if click and self.bar[1]>=0:self.activate(self.bar[0][self.bar[1]][-1])
        return click or old!=self.bar[1]
    def point(self,x,y,click):
        if self.shut:return False
        old=self.focus;self.bar[1]=-1
        self.focus=next((i for i,(a,b,w,h,_) in enumerate(self.targets) if a<=x<a+w and b<=y<b+h),-1)
        if click and self.focus>=0:
            tx,_,tw,_,target=self.targets[self.focus]
            self.at=min(1,max(0,(x-tx)/tw))
            if target in ('photo','record') and hasattr(self,'hide'):
                self.hide();time.sleep(.25)
            self.activate(target);self.at=None
        return click or old!=self.focus
    def hands(self,visible,handpath):
        try:
            data=json.loads(handpath.read_text())
            if time.monotonic()-data['monotonic']>.5 or not data['hands']:raise ValueError()
            p=data['hands'][0]
        except (OSError,ValueError,KeyError):
            self.hand=None;self.lastpinch=False
            return False
        pos=tuple(min(1,max(0,(v-.15)/.7))*s for v,s in zip(p[8],(W,H)))
        self.hand=pos if self.hand is None else tuple(.55*a+.45*b for a,b in zip(self.hand,pos))
        d=math.dist(p[4][:2],p[8][:2])/max(.01,math.dist(p[5][:2],p[17][:2]))
        click=d<.28 and not self.lastpinch
        if d<.28:self.lastpinch=True
        if d>.5:self.lastpinch=False
        if visible:self.point(*self.hand,click)
        return click
