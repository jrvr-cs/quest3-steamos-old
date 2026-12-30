"""Play the Steam Frame startup movie from the installed Steam client."""

import math
import os
import queue
import subprocess
import tempfile
import threading
import time
from pathlib import Path

MOVIE = "steamframe_startup_450x450.webm"
STEAM = Path("/home/steamos/.local/share/Steam")
FPS = 30
SIDE = 320
STRIDE = SIDE * 4
ROW = 2 * STRIDE
FRAME = ROW * SIDE
SOUND_RATE = 48000
SOUND_CHANNELS = 2
SOUND_SINK = "q3s_speakers"


def sound_enabled(cmdline):
    return "quest3_basic=1" not in cmdline.split()


def settings(cmdline):
    options = dict(word.split("=", 1) for word in cmdline.split() if "=" in word)
    if options.get("quest3_log") == "1" or options.get("q3s_vrauto") == "0":
        return None
    try:
        shift = int(options.get("quest3_shift", "144"))
        tilt = float(options.get("quest3_tilt", "21"))
        if -500 <= shift <= 500 and math.isfinite(tilt) and -45 <= tilt <= 45:
            return shift, tilt
    except ValueError:
        pass
    return 144, 21.0


def source(home=STEAM):
    path = home / "steamui" / "movies" / MOVIE
    return path if path.is_file() else None


def command(ffmpeg, path, tilt):
    # In scanout order, the first panel tilts the opposite way to the second.
    # The panels scan the picture upside down, like the desktop scanout.
    angle = math.radians(tilt)
    filters = (
        f"[0:v]fps={FPS},scale=224:224:force_original_aspect_ratio=decrease,"
        "pad=224:224:(ow-iw)/2:(oh-ih)/2,split[a][b];"
        f"[a]rotate={angle:.8f}:ow={SIDE}:oh={SIDE}:fillcolor=black,hflip,vflip[l];"
        f"[b]rotate={-angle:.8f}:ow={SIDE}:oh={SIDE}:fillcolor=black,hflip,vflip[r];"
        "[l][r]hstack[v]"
    )
    return [
        ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-threads", "2", "-i", os.fspath(path), "-filter_complex_threads", "1",
        "-filter_complex", filters, "-map", "[v]", "-an", "-t", "8",
        "-c:v", "rawvideo", "-threads:v", "1", "-pix_fmt", "bgr0", "-f", "rawvideo", "pipe:1",
    ]


def sound_command(path):
    return [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-threads", "1",
        "-i", os.fspath(path), "-map", "0:a:0", "-vn", "-af", "aresample=async=1:first_pts=0",
        "-t", "8", "-ar", str(SOUND_RATE), "-ac", str(SOUND_CHANNELS),
        "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1",
    ]


def sound_log(message):
    with open("/dev/kmsg", "w") as log:
        print(f"<6>q3s-boot-sound: {message}", file=log)


class BootSound:
    def __init__(self, path):
        self.ready = threading.Event()
        self.start = threading.Event()
        self.cancelled = threading.Event()
        threading.Thread(target=self.run, args=(path,), daemon=True).start()

    def run(self, path):
        import pwd

        try:
            # Put bounded PCM in RAM so the playback process can drain it independently.
            with tempfile.TemporaryFile(dir="/run") as pcm:
                decoded = subprocess.run(sound_command(path), stdout=pcm, stderr=subprocess.DEVNULL, timeout=20)
                size = pcm.tell()
                if decoded.returncode or not size:
                    sound_log(f"startup audio unavailable (decoder {decoded.returncode})")
                    return
                if self.cancelled.is_set():
                    return
                pcm.seek(0)
                user = pwd.getpwnam("steamos")
                runtime = f"/run/user/{user.pw_uid}"
                server = f"--server=unix:{runtime}/pulse/native"
                client = dict(user=user.pw_uid, group=user.pw_gid, extra_groups=[],
                              env={**os.environ, "HOME": user.pw_dir, "XDG_RUNTIME_DIR": runtime})
                jack = subprocess.run(
                    ["amixer", "-c", "0", "cget", "iface=CARD,name=AK4333 Headphone Jack"],
                    capture_output=True, timeout=1,
                )
                if b"values=on" in jack.stdout:
                    sound_log("startup audio skipped while headphones are connected")
                    return
                if not self.wait_for_sink(server, client):
                    return
                self.ready.set()
                while not self.start.wait(0.05):
                    if self.cancelled.is_set():
                        return
                if self.cancelled.is_set():
                    return
                self.play(pcm, size, server, client)
        except (OSError, KeyError, subprocess.TimeoutExpired) as error:
            sound_log(f"startup audio unavailable: {error}")
        finally:
            self.ready.set()

    def wait_for_sink(self, server, client):
        while not self.cancelled.is_set():
            try:
                sinks = subprocess.run(
                    ["pactl", server, "list", "short", "sinks"], capture_output=True, timeout=1, **client,
                )
                if any(sink.split(b"\t")[1:2] == [SOUND_SINK.encode()] for sink in sinks.stdout.splitlines()):
                    return True
            except subprocess.TimeoutExpired:
                pass
            self.cancelled.wait(0.2)
        return False

    def play(self, pcm, size, server, client):
        cmd = [
            "paplay", "--raw", "--format=s16le", f"--rate={SOUND_RATE}",
            f"--channels={SOUND_CHANNELS}", f"--device={SOUND_SINK}",
            server, "--latency-msec=80",
            "--stream-name=Steam Frame startup",
        ]
        with subprocess.Popen(cmd, stdin=pcm, stderr=subprocess.PIPE, **client) as player:
            duration = size / (SOUND_RATE * SOUND_CHANNELS * 2)
            sound_log(f"playing {duration:.3f}s through {SOUND_SINK}")
            deadline = time.monotonic() + duration + 3
            while player.poll() is None:
                if self.cancelled.wait(0.05) or time.monotonic() >= deadline:
                    player.kill()
                    sound_log("startup audio stopped")
                    return
            if player.returncode:
                detail = player.stderr.read(512).decode(errors="replace").strip()
                sound_log(f"speaker playback failed ({player.returncode}): {detail}")
            else:
                sound_log("speaker playback drained")


def panel_positions(width, height, pitch, shift):
    y = (height - SIDE) // 2
    x = (width // 4 + shift - SIDE // 2, width * 3 // 4 - shift - SIDE // 2)
    if y < 0 or x[0] < 0 or x[0] + SIDE > width // 2 or x[1] < width // 2 or x[1] + SIDE > width:
        raise ValueError("boot animation is outside the eye panels")
    return tuple(y * pitch + a * 4 for a in x)


def paint(mapping, frame, positions, pitch):
    frame = memoryview(frame)
    left, right = positions
    for row in range(SIDE):
        pixel = row * ROW
        target = row * pitch
        mapping[left + target:left + target + STRIDE] = frame[pixel:pixel + STRIDE]
        mapping[right + target:right + target + STRIDE] = frame[pixel + STRIDE:pixel + ROW]


class Movie:
    def __init__(self, buffer, width, height, pitch, shift, tilt, path, sound=False):
        self.positions = panel_positions(width, height, pitch, shift)
        self.mapping, self.pitch = buffer, pitch
        self.pending = queue.Queue(maxsize=6)
        self.stopping = threading.Event()
        self.next_frame = 0.0
        self.frames = 0
        self.finished = False
        self.returncode = None
        self.deadline = time.monotonic() + 25
        self.sound_deadline = None
        self.process = subprocess.Popen(
            command("ffmpeg", path, tilt),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        threading.Thread(target=self.decode, daemon=True).start()
        self.sound = BootSound(path) if sound else None

    def decode(self):
        try:
            with self.process.stdout as output:
                while not self.stopping.is_set():
                    frame = output.read(FRAME)
                    if len(frame) != FRAME:
                        break
                    while not self.stopping.is_set():
                        try:
                            self.pending.put(frame, timeout=0.1)
                        except queue.Full:
                            continue
                        break
        finally:
            self.returncode = self.process.wait()
            self.finished = True

    def step(self):
        now = time.monotonic()
        if now >= self.deadline:
            return False
        if now < self.next_frame:
            return True
        if self.sound and not self.frames and not self.sound.ready.is_set() and not self.pending.empty():
            # PipeWire can start after the video decoder. Keep the loading picture until
            # the speaker sink is ready, then fall back to video alone if it is missing.
            if self.sound_deadline is None:
                self.sound_deadline = now + 8
            if now < self.sound_deadline:
                return True
            self.sound.cancelled.set()
            sound_log("speaker sink did not become ready in time")
        try:
            frame = self.pending.get_nowait()
        except queue.Empty:
            return not self.finished
        paint(self.mapping, frame, self.positions, self.pitch)
        self.frames += 1
        # Pace the decoder's frames here so container timestamps cannot stall playback.
        self.next_frame = max(now, self.next_frame + 1 / FPS) if self.frames > 1 else now + 1 / FPS
        return True

    def play_sound(self):
        if self.sound:
            self.sound.start.set()

    def close(self, drain_sound=False):
        if self.sound and not drain_sound:
            self.sound.cancelled.set()
        self.stopping.set()
        try:
            if self.process.poll() is None:
                self.process.kill()
        except ProcessLookupError:
            pass
        self.mapping.close()
