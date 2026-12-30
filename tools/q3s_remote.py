#!/usr/bin/env python3
"""A window with the desktop of the SteamOS that runs on a Quest 3S; mouse and keyboard work in it.

    q3s_remote.py [seconds]     with seconds: measures for that long, prints the pictures per second and closes

Goes over the headset's USB cable (tools/q3s_serve.py has to be running; quest3s/remote.py is the other end).
Needs Pillow (python -m pip install pillow). The title shows how many new pictures a second the window draws.
What you type, passwords too, goes to the headset only and is not saved here.
"""
import io
import struct
import sys
import threading
import time
import tkinter

from PIL import Image, ImageTk

import q3s_serve

SCALE = 2      # the pictures are half the size of the headset's desktop, 1832 x 1920
AHEAD = 2      # pictures asked for in advance: one is made while the other is on the cable
BUTTONS = (('SteamVR on / off', 'r vr'), ('Centre the view', 'r centre'), ('Calibrate head rotation', 'k'), ('Test position tracking', 'r tracking'),
           ('Cameras on / off', 'r eyes'), ('Draw the boundary', 'r draw'), ('Test the cameras', 'r look'), ('Tune the tracking', 'r tune'), ('Late aiming on / off', 'r aim'), ('Check the picture', 'r check'), ('Level the view', 'r level'), ('Bluetooth on / off', 'r bluetooth'), ('Memory on the PC on / off', 'r memory'), ('Send a game report', 'r game'), ('Game colours wrong?', 'r picture'))


def pictures(link):
    """Asks for pictures without end and gives them as JPEG."""
    link.sendall(b'f\n' * AHEAD)
    while True:
        length, = struct.unpack('>I', q3s_serve.receive(link, 4))
        yield q3s_serve.receive(link, length)
        link.sendall(b'f\n')


def rate(times):
    """Pictures per second and the longest wait, from the moments they were drawn."""
    waits = [b - a for a, b in zip(times, times[1:])]
    return (len(waits) / sum(waits), max(waits)) if waits else (0, 0)


class Remote:
    def __init__(self):
        self.link = None
        self.window = tkinter.Tk()
        self.window.title('Quest 3 - waiting for the desktop')
        self.window.resizable(False, False)
        self.label = tkinter.Label(self.window, borderwidth=0, background='black', width=90, height=40)
        self.label.pack()
        bar = tkinter.Frame(self.window)
        bar.pack(fill='x')
        for text, what in BUTTONS:
            button = tkinter.Button(bar, text=text, takefocus=0, command=lambda w=what: self.send(w) if ' ' in w else self.hotkey(w))
            place = len(bar.grid_slaves())
            button.grid(row=place // 4, column=place % 4, padx=4, pady=4, sticky='ew')
        self.new = self.picture = None
        self.drawn, self.shown = [], 0
        self.label.bind('<Motion>', lambda e: self.send(f'm {e.x * SCALE} {e.y * SCALE}'))
        self.label.bind('<ButtonPress>', lambda e: self.send(f'b {e.num} 1'))
        self.label.bind('<ButtonRelease>', lambda e: self.send(f'b {e.num} 0'))
        self.label.bind('<MouseWheel>', lambda e: [self.send(f'b {4 if e.delta > 0 else 5} {down}') for down in (1, 0)])
        self.window.bind('<KeyPress>', lambda e: self.send(f'k {e.keysym} 1') or 'break')
        self.window.bind('<KeyRelease>', lambda e: self.send(f'k {e.keysym} 0') or 'break')
        self.window.bind('<FocusOut>', lambda e: [self.send(f'k {k} 0') for k in ('Shift_L', 'Control_L', 'Alt_L')])
        self.window.bind('<<Picture>>', self.show)
        self.window.after(0, threading.Thread(target=self.receive, daemon=True).start)
        self.window.after(1000, self.count)

    def hotkey(self, key):
        for name, down in [('Control_L', 1), ('Alt_L', 1), (key, 1), (key, 0), ('Alt_L', 0), ('Control_L', 0)]:
            self.send(f'k {name} {down}')

    def send(self, line):
        try:
            if self.link:
                self.link.sendall(line.encode() + b'\n')
        except OSError:
            pass

    def receive(self):
        while True:
            link = q3s_serve.find(q3s_serve.PORT + 3)
            try:
                if not q3s_serve.receive(link, 4):   # the size of the desktop
                    raise OSError
                self.link = link
                for jpeg in pictures(link):
                    image = Image.open(io.BytesIO(jpeg))
                    image.load()
                    self.new = image
                    self.window.event_generate('<<Picture>>', when='tail')
            except (OSError, TypeError, struct.error):   # the headset restarted
                self.link = None
                link.close()
                time.sleep(1)

    def show(self, _):
        image, self.new = self.new, None
        if not image:   # a later one was drawn already
            return
        if not self.picture:
            self.picture = ImageTk.PhotoImage('RGB', image.size)
            self.label.configure(image=self.picture, width=image.width, height=image.height)
        self.picture.paste(image)
        self.drawn.append(time.perf_counter())

    def count(self):
        new, self.shown = len(self.drawn) - self.shown, len(self.drawn)
        if self.link:
            self.window.title(f'Quest 3 - {new} pictures/s')
        self.window.after(1000, self.count)


if __name__ == '__main__':
    remote = Remote()
    if len(sys.argv) > 1:
        remote.window.after(int(float(sys.argv[1]) * 1000), remote.window.destroy)
    remote.window.mainloop()
    if len(sys.argv) > 1:
        print('window on the PC: %.1f pictures/s, longest wait %.0f ms' % (rate(remote.drawn)[0], rate(remote.drawn)[1] * 1000))
