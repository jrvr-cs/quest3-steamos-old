#!/usr/bin/env python3
"""Serves a SteamOS disk image to a Quest 3S over its USB cable (quest3s/q3nbd.c is the other end).

    q3s_serve.py <rootfs.img>

The image is only read. What the headset writes goes into <rootfs.img>.changes next to it, so SteamOS keeps its settings
and nothing is written to the headset's own storage. What does not fit into the image goes into <rootfs.img>.more, which
takes only as much space on the PC as SteamOS uses. Delete both files to start over with a fresh SteamOS.
The headset's whole log goes to quest3s/logs/<date>-steamos/kernel.log while it runs.

Looks for the headset on every network link of this PC until it answers, then serves until the headset restarts.
Needs no administrator rights: Windows gives every link an IPv6 address by itself, and the PC is the one that connects.
"""
import hashlib
import mmap
import os
import shutil
import socket
import struct
import sys
import threading
import time

# from the fixed MAC address 02:51:33:53:00:01 that quest3s/init-ramtest gives the headset
HEADSET, PORT = 'fe80::51:33ff:fe53:1', 10809
REQUEST, REPLY = struct.Struct('>IIQQI'), struct.Struct('>IIQ')
READ, WRITE, DISCONNECT, FLUSH = 0, 1, 2, 3
EIO, EINVAL = 5, 22
BLOCK = 4096
GIB = 1 << 30
KEEP_FREE, LARGEST = 20 * GIB, 200 * GIB


def sparse(file):
    if os.name != 'nt':
        return True
    import ctypes
    import msvcrt
    from ctypes import wintypes
    control = ctypes.WinDLL('kernel32', use_last_error=True).DeviceIoControl
    control.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID)
    control.restype = wintypes.BOOL
    return bool(control(msvcrt.get_osfhandle(file.fileno()), 0x900C4, None, 0, None, 0, ctypes.byref(wintypes.DWORD()), None))


def receive_file(file, count):
    data = bytearray()
    while len(data) < count:
        piece = file.read(count - len(data))
        if not piece:
            raise OSError('the disk file is shorter than it was')
        data += piece
    return bytes(data)


class Disk:
    """The image plus the changes: a file of records, 8 bytes block number + the block. A block has one record."""
    RECORD = 8 + BLOCK

    def __init__(self, path, grow=False):
        with open(path, 'rb') as f:
            self.size = self.base = os.fstat(f.fileno()).st_size
            self.image = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        open(path + '.changes', 'ab').close()
        self.changes = open(path + '.changes', 'r+b')
        self.where = {}
        # a record that was cut off (PC switched off) was never confirmed to the headset by a flush: it is overwritten
        self.count = os.path.getsize(path + '.changes') // self.RECORD
        if self.count > 1 << 18:
            print('reading what SteamOS has stored', flush=True)
        with open(path + '.changes', 'rb', buffering=0) as f:
            for first in range(0, self.count, 1024):
                piece = receive_file(f, min(1024, self.count - first) * self.RECORD)
                for n in range(len(piece) // self.RECORD):
                    self.where[int.from_bytes(piece[n * self.RECORD:n * self.RECORD + 8], 'big')] = first + n
        self.more = None
        if grow or os.path.exists(path + '.more'):
            self.extend(path + '.more', grow)

    def extend(self, path, grow):
        open(path, 'ab').close()
        self.more = open(path, 'r+b', buffering=0)
        have = os.path.getsize(path)
        room = shutil.disk_usage(os.path.dirname(os.path.abspath(path))).free - KEEP_FREE
        want = min(LARGEST - self.base, room) // GIB * GIB
        if grow and want > have:
            try:
                if sparse(self.more):
                    self.more.seek(want - BLOCK)
                    self.more.write(bytes(BLOCK))
                    have = want
                else:
                    print('the disk stays as it is: this drive cannot hold a file with gaps', flush=True)
            except OSError as e:
                print('the disk stays as it is:', e, flush=True)
        self.size = self.base + have // BLOCK * BLOCK

    def valid(self, offset, length):
        return offset % BLOCK == 0 and length % BLOCK == 0 and offset + length <= self.size

    def read(self, offset, length):
        if offset + length > self.base:
            inside = max(0, self.base - offset)
            self.more.seek(offset + inside - self.base)
            rest = receive_file(self.more, length - inside)
            return bytes(self.read(offset, inside)) + rest if inside else rest
        data = self.image[offset:offset + length]
        changed = [b for b in range(offset // BLOCK, (offset + length) // BLOCK) if b in self.where] if self.where else []
        if changed:
            data = bytearray(data)
            for b in changed:
                self.changes.seek(self.where[b] * self.RECORD + 8)
                at = b * BLOCK - offset
                data[at:at + BLOCK] = self.changes.read(BLOCK)
        return data

    def write(self, offset, data):
        if offset + len(data) > self.base:
            inside = max(0, self.base - offset)
            self.more.seek(offset + inside - self.base)
            rest = memoryview(data)[inside:]
            while rest:
                rest = rest[self.more.write(rest):]
            data = data[:inside]
        for at in range(0, len(data), BLOCK):
            b = (offset + at) // BLOCK
            n = self.where.get(b, self.count)
            self.changes.seek(n * self.RECORD)
            self.changes.write(struct.pack('>Q', b) + data[at:at + BLOCK])
            if n == self.count:
                self.where[b] = n
                self.count += 1

    def flush(self):
        self.changes.flush()
        os.fsync(self.changes.fileno())
        if self.more:
            os.fsync(self.more.fileno())


def answer(disk, link):
    """Handles one request; False when the headset is done."""
    header = receive(link, REQUEST.size)
    if not header:
        return False
    magic, kind, handle, offset, length = REQUEST.unpack(header)
    if magic != 0x25609513:
        raise ValueError(f'not an NBD request: {header.hex()}')
    kind &= 0xffff
    if kind == DISCONNECT:
        return False
    written = receive(link, length) if kind == WRITE else b''
    if written is None:
        return False
    error, data = 0, b''
    if kind == FLUSH:
        disk.flush()
    elif kind not in (READ, WRITE):
        error = EINVAL
    elif not disk.valid(offset, length):
        error = EIO
    elif kind == READ:
        try:
            data = disk.read(offset, length)
        except OSError as e:
            print(e, flush=True)
            error = EIO
    else:
        try:
            disk.write(offset, written)
        except OSError as e:   # the PC's disk is full
            print(e, flush=True)
            error = EIO
    link.sendall(REPLY.pack(0x67446698, error, handle) + data)
    return True


def receive(link, count):
    data = bytearray()
    while len(data) < count:
        part = link.recv(count - len(data))
        if not part:
            return None
        data += part
    return data


def log_line(record):
    """One line of /dev/kmsg as dmesg shows it: b'6,1234,5678901,-;text' -> b'[    5.678901] text'; b'' for a record's extra fields."""
    head, found, text = record.partition(b';')
    if not found or record.startswith(b' '):
        return b''
    return b'[%12.6f] %s\n' % (int(head.split(b',')[2]) / 1e6, text)


SHOWN = ((b'q3s-battery: ', 'battery'), (b'q3s-hardware: Bluetooth ', 'Bluetooth'), (b'q3s-game: ', 'game'), (b'q3s-loading: ', 'start video'), (b'q3s-memory: moving ', 'memory: moving'), (b'q3s-memory: the PC', 'memory: the PC'), (b'Bluetooth: hci0: advertis', 'Bluetooth: advertis'), (b'q3s-tracking: ', 'tracking'), (b'q3s-room: ', 'room'), (b'q3s-sound: sound goes', 'sound: it goes'), (b'q3s-sound: the headphones', 'sound: the headphones'), (b'q3s-vr: SteamVR running', 'SteamVR is running'), (b'q3s-vrd: SteamVR stopped', 'SteamVR has stopped'))


def save_log(link, path):
    with open(path, 'wb', buffering=0) as f, link, link.makefile('rb') as records:
        try:
            for record in records:
                line = log_line(record.rstrip(b'\n'))
                f.write(line)
                for mark, name in SHOWN:
                    if mark in line:
                        print(f"{time.strftime('%X')} {name}: {line.split(mark, 1)[1].decode('utf-8', 'replace').strip()}", flush=True)
        except OSError:   # the headset restarted
            pass


def send_extras(path):
    """Meta's own files for the audio DSP, copied from this headset (Quest 3): sent when the headset has other ones or none."""
    try:
        with open(path, 'rb') as f:
            data = f.read()
        with find(PORT + 4) as link:
            link.sendall(hashlib.sha256(data).digest() + struct.pack('>Q', len(data)))
            if receive(link, 1) == b'S':
                print(f'sending the files for charging and sound: {len(data) >> 20} MiB', flush=True)
                link.sendall(data)
                print('charging and sound:', 'files arrived' if receive(link, 1) == b'K' else 'the headset did not take the files', flush=True)
            else:
                print('charging and sound: the headset has the files', flush=True)
    except OSError as e:
        print('charging and sound:', e, flush=True)


def send_tracking(path):
    while True:
        try:
            digest = hashlib.sha256()
            with find(PORT + 6, 2) as link, open(path, 'rb') as f:
                while piece := f.read(1 << 20):
                    digest.update(piece)
                size = f.tell()
                link.settimeout(300)
                link.sendall(digest.digest() + struct.pack('>Q', size))
                if receive(link, 1) == b'S':
                    print(f'sending the tracking files: {size >> 20} MiB', flush=True)
                    f.seek(0)
                    link.sendfile(f)
                    print('tracking files:', 'arrived' if receive(link, 1) == b'K' else 'the headset did not take them', flush=True)
                else:
                    print('tracking files: the headset has them', flush=True)
        except (OSError, TypeError) as e:
            print('tracking files:', e, flush=True)
        time.sleep(3)


def save_reports(folder):
    while True:
        try:
            data = bytearray()
            with find(PORT + 5, 2) as link:
                link.settimeout(120)
                while piece := link.recv(1 << 20):
                    data += piece
            if data:
                path = os.path.join(folder, time.strftime('tracking-%H%M%S.tar.gz'))
                with open(path, 'wb') as f:
                    f.write(data)
                print('report saved:', path, flush=True)
        except OSError as e:
            print('report:', e, flush=True)
        time.sleep(3)


def find(port=PORT, pause=0.5):
    while True:
        for index, _ in socket.if_nameindex():
            link = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            link.settimeout(0.3)
            try:
                link.connect((HEADSET, port, 0, index))
            except OSError:
                link.close()
                continue
            link.settimeout(None)
            link.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            return link
        time.sleep(pause)


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    disk = Disk(sys.argv[1], grow=True)
    print(f'{disk.size / GIB:.0f} GB for SteamOS', flush=True)
    print(f'{disk.count * BLOCK >> 20} MiB of changes, waiting for the headset', flush=True)
    if os.environ.get('Q3_READY'):
        open(os.environ['Q3_READY'], 'w').close()
    link = find()
    print(f'{time.strftime("%X")} connected', flush=True)
    link.sendall(b'Q3SDISK1' + struct.pack('>Q', disk.size))
    logs = os.path.join(os.environ.get('Q3_LOGS') or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'quest3s', 'logs'), time.strftime('%Y-%m-%d-%H%M-steamos'))
    os.makedirs(logs, exist_ok=True)
    threading.Thread(target=lambda: save_log(find(PORT + 1), os.path.join(logs, 'kernel.log')), daemon=True).start()
    print('log:', logs, flush=True)
    if os.path.isfile(os.environ.get('Q3_EXTRAS', '')):
        threading.Thread(target=send_extras, args=(os.environ['Q3_EXTRAS'],), daemon=True).start()
    if os.path.isfile(os.environ.get('Q3_TRACKING', '')):
        threading.Thread(target=send_tracking, args=(os.environ['Q3_TRACKING'],), daemon=True).start()
    threading.Thread(target=save_reports, args=(logs,), daemon=True).start()
    try:
        while answer(disk, link):
            pass
    except OSError as e:   # reset, or nothing heard from the headset any more
        print(e, flush=True)
    disk.flush()
    print(f'{time.strftime("%X")} ended, {disk.count * BLOCK >> 20} MiB of changes', flush=True)


if __name__ == '__main__':
    main()
