"""Install the Quest 3 movie player into the upstream KMS handoff."""

from pathlib import Path

KMS = "  cat > $NR/usr/bin/q3skms <<'Q2KMS_EOF'\n"
STARTUP = """    movie = None
    fallback_load = None
    movie_fb = None
    def discard_movie(drain_sound=False):
        nonlocal movie, movie_fb
        if movie:
            movie.close(drain_sound)
            movie = None
        if movie_fb:
            drop_fbs([movie_fb])
            movie_fb = None
    if quest3 and split and not os.path.exists('/run/q3sloaded'):
        movie_buffer = None
        try:
            import q3bootanim
            cmdline = open('/proc/cmdline').read()
            alignment = q3bootanim.settings(cmdline)
            path = q3bootanim.source() if alignment else None
            if alignment and path:
                movie_width, movie_height = W // 2, H // 2
                h_, p_, s_, f_ = mkfb(movie_width, movie_height)
                movie_fb = [h_, f_, -1]
                movie_request = pair_req(split, f_, movie_width, movie_height)
                atomic(fd, movie_request, 0x0100)
                at_ = struct.unpack_from('<Q', ioctl(fd, IOWR(0xB3, 16), struct.pack('<IIQ', h_, 0, 0)), 8)[0]
                movie_buffer = mmap.mmap(fd, s_, offset=at_)
                shift, tilt = alignment
                movie = q3bootanim.Movie(movie_buffer, movie_width, movie_height, p_, shift // 2, tilt, path,
                                         sound=q3bootanim.sound_enabled(cmdline))
                P('kmsd: decoding Steam Frame startup movie: %s' % path.name)
            elif alignment:
                P('kmsd: Steam Frame startup movie missing from the installed Steam client')
        except (ImportError, OSError, ValueError) as e:
            P('kmsd: cannot start the Steam Frame startup movie: %s' % e)
            if movie is None and movie_buffer is not None:
                movie_buffer.close()
            discard_movie()
"""
RELEASE = """        if movie:
            P('kmsd: startup movie handed off after %d frames' % movie.frames)
            discard_movie()
        if fallback_load:
            drop_fbs([fallback_load])
            fallback_load = None
"""
TICK = """            if movie and not load and (blanked or (vr and vr['kind'] == 'vr' and onscreen is not None)
                                      or os.path.exists('/run/q3sloaded')):
                discard_movie()
            if movie:
                running = movie.step()
                if movie_fb and movie.frames:
                    try:
                        atomic(fd, movie_request, 0)
                    except OSError as e:
                        P('kmsd: cannot show the Steam Frame startup movie: %s' % e)
                        discard_movie()
                    else:
                        fallback_load, load, movie_fb = load, movie_fb, None
                        P('kmsd: Steam Frame startup movie on the panel')
                        movie.play_sound()
                if movie and not running:
                    P('kmsd: startup movie ended after %d frames (decoder %s)' %
                      (movie.frames, 'timed out' if movie.returncode is None else movie.returncode))
                    if movie_fb:
                        discard_movie()
                    elif fallback_load:
                        try:
                            atomic(fd, pair_req(split, fallback_load[1], W, H), 0)
                        except OSError as e:
                            P('kmsd: cannot restore the loading picture: %s' % e)
                            load_end(True)
                        else:
                            discard_movie(drain_sound=movie.returncode == 0)
                            drop_fbs([load])
                            load, fallback_load = fallback_load, None
                    else:
                        load_end(True)
"""


def once(text, old, new):
    if text.count(old) != 1:
        raise ValueError(f"unexpected KMS layout near {old.strip()!r}")
    return text.replace(old, new, 1)


def patch_init(data):
    text = data.decode()
    if STARTUP in text:
        return data
    before, marker, remainder = text.partition(KMS)
    if not marker:
        raise ValueError("the Quest 3 KMS installer was not found")
    body, end, after = remainder.partition("\nQ2KMS_EOF\n")
    if not end:
        raise ValueError("the Quest 3 KMS installer did not end")
    preamble, serve, body = body.partition("def serve(fd, info):\n")
    if not serve:
        raise ValueError("the Quest 3 KMS service was not found")
    anchor = "    load_until = time.monotonic() + 180 if split else 0   # desk-457: the loading picture stays no longer than this\n"
    body = once(body, anchor, anchor + STARTUP)
    body = once(body, "        nonlocal load, load_until, queued\n",
                "        nonlocal load, load_until, queued, movie, fallback_load\n")
    anchor = "        drop_fbs([load]); load = None\n"
    body = once(body, anchor, RELEASE + anchor)
    anchor = "            rd, _, _ = select.select(rl, [], [], 0.05 if hz_req else 0.2 if load else 5.0)\n"
    body = once(body, anchor, TICK +
                "            rd, _, _ = select.select(rl, [], [], 0.016 if movie else 0.05 if hz_req else 0.2 if load else 5.0)\n")
    install = '  cp /etc/q3bootanim.py "$NR/usr/bin/q3bootanim.py"\n'
    return (before + install + marker + preamble + serve + body + end + after).encode()


def install(files):
    body, mode = files["init.q3s"]
    files["init.q3s"] = patch_init(body), mode
    player = Path(__file__).with_name("q3bootanim.py").read_bytes().replace(b"\r\n", b"\n")
    files["etc/q3bootanim.py"] = player, 0o100644
