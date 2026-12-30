#!/usr/bin/python3
"""Read one eye from the active KMS framebuffer on request. Never change DRM state."""
import ctypes,fcntl,mmap,os,socket,struct,time
from contextlib import closing

def ioctl(fd,nr,fmt,*args):
    buf=bytearray(struct.pack('<'+fmt,*args))
    fcntl.ioctl(fd,0xc0006400 | len(buf)<<16 | nr,buf)
    return struct.unpack('<'+fmt,buf)

def active(fd):
    _,n=ioctl(fd,0xb5,'QI4x',0,0)
    ids=(ctypes.c_uint32*n)()
    ioctl(fd,0xb5,'QI4x',ctypes.addressof(ids),n)
    for pid in ids:
        _,crtc,fb,*_=ioctl(fd,0xb6,'6IQ',pid,0,0,0,0,0,0)
        if crtc and fb:return fb
    raise RuntimeError('No active plane')

def mapping(fd,fb):
    _,w,h,p,bpp,depth,handle=ioctl(fd,0xad,'7I',fb,0,0,0,0,0,0)
    if not (handle and bpp==32 and 0<w<=1920 and 0<h<=3664 and w*4<=p<=8192):
        raise RuntimeError('Unsupported scanout format')
    _,_,off=ioctl(fd,0xb3,'IIQ',handle,0,0)
    return w,h//2,p,mmap.mmap(fd,p*(h//2),flags=mmap.MAP_SHARED,prot=mmap.PROT_READ,offset=off)

def copy_frame(buf,w,h,p,video):
    # The encoder outputs 960x916 before rotation. At native resolution
    # gather alternate rows directly from scanout, then scale horizontally.
    if video and (w,h)==(1920,1832):
        view=memoryview(buf)
        return h//2,b''.join(view[i:i+p] for i in range(0,h*p,2*p))
    return h,buf[:]

CACHE_LIMIT=4

def serve(conn):
    cache={}
    try:
        with open('/dev/dri/card0','rb+',buffering=0) as dev:
            fd=dev.fileno()
            fcntl.ioctl(fd,0x4010640d,struct.pack('<QQ',2,1))
            conn.settimeout(4)
            while (request:=conn.recv(1)) in (b'F',b'V'):
                # SteamVR draws into this buffer again soon after it left the screen, and the display's memory is slow to read
                # (20 to 50 ms): read too late, the picture had black lines.  So start right after a new picture came up, and
                # send only when it is copied.  One more try if that copy was a slow one.
                for attempt in range(2):
                    fb=old=active(fd);end=time.monotonic()+.03   # nothing new: standby, no hurry then
                    while fb==old and time.monotonic()<end:time.sleep(.001);fb=active(fd)
                    if fb in cache:cache[fb]=cache.pop(fb)
                    else:
                        if len(cache)>=CACHE_LIMIT:
                            _,_,_,stale=cache.pop(next(iter(cache)))
                            stale.close()
                        cache[fb]=mapping(fd,fb)
                    w,h,p,buf=cache[fb]
                    start=time.monotonic();rows,data=copy_frame(buf,w,h,p,request==b'V')
                    if fb==old or time.monotonic()-start<.034:break
                conn.sendall(struct.pack('<III',w,rows,p))
                conn.sendall(data)
    finally:
        for _,_,_,buf in cache.values():
            try:buf.close()
            except (BufferError,OSError,ValueError):pass

if __name__=='__main__':
    path='/run/q2-capture.sock'
    with socket.socket(socket.AF_UNIX) as server:
        if os.path.exists(path):os.unlink(path)
        server.bind(path)
        os.chown(path,1000,1000)
        os.chmod(path,0o600)
        server.listen(2)
        while True:
            with closing(server.accept()[0]) as client:
                if struct.unpack('3i',client.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))[1] not in (0,1000):continue
                try:serve(client)
                except (OSError,RuntimeError,ValueError) as e:print(e,flush=True)
