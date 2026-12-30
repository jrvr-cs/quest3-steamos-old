#!/usr/bin/python3
"""Applies what the Settings page of panel.py asks for (/run/user/1000/q2-set).  Root, started by q2-settings.path; only
these files with only these values can be written."""
import json,os,subprocess as sp,sys,time
from pathlib import Path
ALLOWED={'uistyle':('quest','steam'),'ctlstyle':('match','quest','steam'),'xrmode':('match','oculus','steamvr'),'apkscale':('1.0','0.85','0.7'),'vrhz':('60','72','90','120'),'vrscale':('1.0','0.85','0.7'),'panelscale':('100','80','65'),'ledlevel':('5','25','100','0')}
CSS=Path('/opt/steamvr/resources/webinterface/dashboard/css/systemui.css')
MARK=b'\n/* q2: Quest menu style */'
# SteamVR's buttons and corner under each window; the Quest window has a strip of its own
RULE=MARK+b'[class*="FrameControlsContainer"],[class*="frameresizehandle_"]{display:none!important}'
MODEL={'quest':'oculus_quest2_q2_','steam':'frame_controller_'}   # q2vrtest adds left / right
def menu_css(style,css=CSS):
    """Also at every start (runtime.py): a SteamVR update brings its own file back."""
    try:
        have=css.read_bytes();want=have.split(MARK)[0]+(RULE if style=='quest' else b'')   # the rest stays byte for byte
        if want==have:return False
        tmp=css.with_name(css.name+'.q2new');tmp.write_bytes(want);tmp.chmod(0o644);os.replace(tmp,css)
        return True
    except OSError as e:print('Menu style:',e,flush=True);return False
def frame_models(vr=Path('/opt/steamvr')):
    """SteamVR looks for a model by its bare name in its own folder; the Steam Frame's are with that controller's driver."""
    for side in ('left','right'):
        name='frame_controller_'+side;link=vr/'resources/rendermodels'/name
        try:
            if (vr/'drivers/frame_controller/resources/rendermodels'/name).is_dir() and not link.exists():
                if link.is_symlink():link.unlink()
                link.symlink_to('../../drivers/frame_controller/resources/rendermodels/'+name)
        except OSError as e:print('Controller model:',e,flush=True)
PATHS={'/input/joystick':'/input/thumbstick','/input/x/click':'/input/dpad_down/click','/input/y/click':'/input/dpad_left/click'}
def touch_models(vr=Path('/opt/steamvr')):
    """Valve's Quest 2 model listens to a Touch controller's inputs; ours come in as the Steam Frame's.  The stick, X and
    Y then never moved.  A model of our own: the same files, its description with the Frame's names."""
    base=vr/'resources/rendermodels'
    for side in ('left','right'):
        old='oculus_quest2_controller_'+side;new='oculus_quest2_q2_'+side
        try:
            j=json.loads((base/old/(old+'.json')).read_text(encoding='utf-8-sig'))
            for part in j['components'].values():
                m=part.get('motion') or {}
                for k,v in m.items():
                    if isinstance(v,str):m[k]=PATHS.get(v,v)
                if m.get('type')=='joystick':m['joystick_path']=m['component_path']
            text=json.dumps(j,indent=1);d=base/new
            if (d/(new+'.json')).exists() and (d/(new+'.json')).read_text()==text:continue
            d.mkdir(exist_ok=True)
            for f in (base/old).iterdir():
                if f.name==old+'.json':continue
                for name in {f.name,f.name.replace(old+'.',new+'.') if f.name.startswith(old+'.') else f.name}:
                    if not (d/name).exists():(d/name).symlink_to('../%s/%s'%(old,f.name))
            (d/(new+'.json')).write_text(text)
        except (OSError,ValueError,KeyError) as e:print('Controller model:',e,flush=True)
def read(folder,key,default):
    try:v=Path(folder,key).read_text().strip()
    except OSError:v=''
    return v if v in ALLOWED[key] else default
def controllers(folder):
    """The look of the controllers: chosen by itself, or like the menus."""
    style=read(folder,'ctlstyle','match')
    if style=='match':style=read(folder,'uistyle','quest')
    frame_models();touch_models()
    model=MODEL[style]
    if style=='quest' and Path('/opt/steamvr/resources/rendermodels').is_dir() and not Path('/opt/steamvr/resources/rendermodels',model+'right').is_dir():model='oculus_quest2_controller_'
    tmp=Path(folder,'ctlmodel.new');tmp.write_text(model+'\n');tmp.replace(Path(folder,'ctlmodel'))
LIVE=Path('/home/steamos/.config/q2/uistyle')   # the panel's own note of a style it switched to while running
def apply(text,folder):
    restart=False
    for line in text.splitlines():
        key,_,value=line.partition(' ')
        if value in ALLOWED.get(key,()):
            tmp=Path(folder,key+'.new');tmp.write_text(value+'\n');tmp.replace(Path(folder,key))
            print(key,'=',value,flush=True)
            if key=='uistyle':
                menu_css(value)
                try:LIVE.unlink(missing_ok=True)   # one truth: this folder
                except OSError as e:print('Menu style:',e,flush=True)
            if key in ('uistyle','ctlstyle'):controllers(folder)
        elif line=='restart now':restart=True
    return restart
def steam_back(wait=time.sleep):
    """Steam can quit for good when SteamVR goes away under it (its launcher then starts it flat, which ends at once)."""
    for _ in range(3):   # its launcher may be about to end
        if sp.run(['pgrep','-f','q2steam-run.sh'],capture_output=True).returncode:
            print('Steam was gone: starting it again',flush=True)
            sp.run(['systemd-run','--no-block','--collect','--unit=q2-steam-req','-p','KillMode=process','/usr/bin/q2steam','start']);return
        wait(3)
def restart():
    state=lambda:sp.run(['q2vr','status'],capture_output=True,text=True).stdout.strip()
    sp.run(['q2vr','stop'])
    for _ in range(90):   # q2vr start does nothing while it still runs
        time.sleep(1)
        if state()=='stopped':break
    else:raise RuntimeError('SteamVR did not stop')
    time.sleep(2)
    sp.run(['q2vr','start'],check=True)
    for _ in range(120):
        time.sleep(1)
        if state()=='running':
            print('SteamVR restarted',flush=True)
            return steam_back()
    raise RuntimeError('SteamVR did not reach running state')
def main(request='/run/user/1000/q2-set',folder='/var/lib/q2'):
    fd=os.open(request,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:text=os.read(fd,400).decode('ascii','replace')
    finally:os.close(fd);os.unlink(request)
    if apply(text,folder):restart()
if __name__=='__main__':
    try:main()
    except OSError as e:
        print(e,file=sys.stderr)
        try:os.unlink('/run/user/1000/q2-set')
        except OSError:pass
