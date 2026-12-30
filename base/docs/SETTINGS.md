# Settings and switches

Most behaviour can be changed without rebuilding anything. The settings are plain files in `/var/lib/q2` on the headset. That folder survives restarts. The boot script rewrites its own files elsewhere (its services, `/usr/bin/q2vrtest` and the files in `/etc` it manages) on every boot, so change behaviour through these settings rather than by editing those files.

They're written as root, from a terminal (Ctrl+Alt+T in the desktop view):

```
sudo touch /var/lib/q2/noautostart          # turn a switch on
sudo rm /var/lib/q2/noautostart             # turn it off again
echo 2 | sudo tee /var/lib/q2/ipdpos        # settings that take a value
```

Most of them apply at the next boot. The Steam ones apply at the next Steam restart.

## Common ones

| File                               | What it does                                                      |
| ---------------------------------- | ----------------------------------------------------------------- |
| `noautostart`                    | Don't start SteamVR and Steam at boot (you get the flat desktop)  |
| `ipdpos` (`1`, `2` or `3`) | IPD slider position by hand (default: read from the slider's sensor when VR starts; 2 if it can't be read) |
| `eyeswap` (`0` or `1`) | Quest 2 defaults to `1` (left eye on the lower panel half). Ctrl+Alt+E toggles the mapping. With the Quest 2 add-on installed, use Settings → Test eye order and check each eye separately. The left eye should see L and the right eye R. |
| `meta_ctl_offset`                | Controller angle and position in SteamVR: `<rx> <ry> <rz degrees> <x> <y> <z metres>`, for the left hand (the right one is mirrored). Default `39.4 0 0 -0.007 0.035 -0.04`; `0` = Meta's pose unchanged |
| `ownbroker`                      | Q1-style build only: use the port's own memory broker instead of Meta's (if head and controllers read as zero) |
| `nombroker`                      | Q1-style build only: start no memory broker at all (head and controllers then read as zero) |
| `oldlens`                        | Use the lens model of the very first Quest 2 batches              |
| `nobuttons`                      | The handling of the power and volume buttons and the LED off      |
| `use_valve_powerbuttond`         | Valve's own power-button daemon instead of the port's (no power menu, no forced power-off) |
| `forceoff_s` (`3` to `8.5`)      | Seconds of holding the power button until the forced power-off (default 8; the headset's own hard reset, which restarts it, comes at about 10) |
| `uistyle` (`steam` or `quest`) | Whose menu: SteamVR's own (default) or the Quest-style one. Also in SteamVR's Settings > Quest 2. `quest` needs `python-cairo` |
| `novibration` | The controllers don't vibrate |
| `nomic` | No microphone. Restart to apply |
| `bootlog` | The kernel log instead of the loading animation while SteamOS starts. `q2_bootlog=1` on the kernel command line shows it from the first moment |
| `noled`                          | Leave the power LED alone                                         |
| `ledlevel`                       | Brightness of the power LED in % (default 5)                      |
| `sleepstandby`                   | Sleep allowed: power button tap and Steam's Sleep button. Made once by default; delete it and restart = sleep off ([SLEEP.md](SLEEP.md)) |
| `tapmenu`                        | A tap on the power button opens the SteamVR menu instead of sleeping |
| `sleeptimeout` (seconds)         | Wake by itself after this time (default: never; deep test: RTC alarm, default 120, 20 to 1800) |
| `sleeptracking` (seconds)        | Stop tracking after this time asleep: saves power, waking takes longer (default: never) |
| `sleepoff` (hours)               | Shut down after this time asleep on battery (default: never; at 5 % battery always) |
| `sleepprox`                      | Wake when the headset is put on (untested sensor; with the deep test: arms the proximity wake-up) |
| `autosleep` (seconds)            | Sleep this long after the headset was taken off (untested sensor; restart after creating it) |
| `sleepnofreeze`                  | Leave Steam, SteamVR and games running while asleep               |
| `allowsuspend` | Without `sleepstandby`: **experimental, UNVERIFIED** kernel `mem` suspend test (mandatory RTC self-wake timer). Not proven to resume yet - see [SLEEP.md](SLEEP.md). |
| `sleepbt_off` | With deep test only: detach `q2btattach` / stop Bluetooth before suspending (`ttyHS0` open makes kernel UART suspend fail `-EBUSY`) and re-attach after. Without it deep refuses if `ttyHS0` is open (for one-off RAM tests use env `Q2SLEEP_SLEEPBT_OFF=1`; `nobt` only prevents BT attach at the next boot) |
| `sleepmode` | With deep test only: `deep` (default, PSCI SoC sleep) or `s2idle` (shallow freeze loop, higher power) |
| `sleepnomute` | Do not mute the sound while asleep |
| `authorized_keys`                | SSH public keys, one per line: at boot they become root's keys and `sshd` starts (key login only). Delete the file and reboot to turn SSH off |
| `pcvr` (empty, `auto` or `manual`) | PC VR over the USB cable ([PCVR.md](PCVR.md)). Empty: asks in the headset when a PC is plugged in; `auto`: starts without asking; `manual`: only with `q2pcvr start` or from Steam's menu. Restart to apply. Opens Steam's debug port on the headset. While it is on, SteamVR's lens correction treats all colours alike (slight colour fringes near the edge) |
| `nofdclean` | Don't let go of shared textures of programs that have ended (SteamVR's compositor then keeps their memory) |

## SteamVR's Settings > Quest 2

Refresh rate and menu style count from the next start of SteamVR; **Restart SteamVR** on the same page does that at once and closes a running game. **Play area** draws walls around the place where you stand when you choose it and when SteamVR starts. They know nothing about your real walls and furniture: clear the space first. The last line shows battery, temperature and the rate in use.

## VR display

These apply when SteamVR starts (`sh /var/lib/q2/q2vrrestart.sh` restarts SteamVR and Steam).

| File            | Default | What it does |
| --------------- | ------- | ------------ |
| `vrhz`          | `72`    | SteamVR's frame rate and the panel mode: `60`, `72`, `90` or `120` (also in SteamVR's Settings > Quest 2, on the Quest panel's Settings page, and with Ctrl+Alt+H). 60 gives heavy games 16.7 ms per picture instead of 13.9, but may flicker. 120 only works if the boot image uses Meta's 120 Hz panel entry, which needs start-up commands of its own; the normal images use the 90 Hz entry (60 to 90), so there it stays at 90 and the kernel log says so (`q2-vr: panel:`). Restart SteamVR to apply. 72 Hz uses Meta's own panel mode through `q2kmsd` (exactly 72.00 Hz, measured from the kernel's vblank timestamps with `tools/q2vblank.py`). SteamVR is told the nominal rate; `Q2VR_MEASUREDHZ=1` uses `q2blit`'s period estimate instead (it drifts) |
| `vblead`        | `15000` | How far (µs) the compositor's vsync comes before the panel refresh it renders for. Too little and frames miss their refresh under load (stutter); at 13000, Steam's panels open in VR made over a third of the frames miss their refresh |
| `photonms`      | `32` (`27` at 90 Hz; calculated, not measured: `35` at 60, `24` at 120) | The time (ms) SteamVR predicts the head pose for, from its vsync. Must match the real vsync-to-panel time (26 ms with the default `vblead`), or fast head turns overshoot or lag |
| `direct`        | `1`     | The compositor draws straight into the display's scanout buffers (no copy per frame, ~1.3 ms of GPU time saved). `0` = the copy below |
| `tw`            | `0`     | How a frame gets to the display when `direct` is off or can't be used: `0` = transfer copy, `2` = exact copy by a compute shader, `1` = experimental timewarp (re-aims each frame at the newest head pose; resamples the picture) |
| `twlate`        | on      | With `tw` = `1`: a missed frame is re-aimed and shown again instead of repeated. `0` = off |
| `kmstrim`       | `0`     | Drop one frame after this many in a row had to wait behind an unfinished page flip (shortens a stuck flip queue). `0` = never |
| `panelscale`    | `80` on Quest 2 at 72 Hz, otherwise `65` | Compositor output as a percentage of panel dimensions. The 80% default (1536×2928) requires both Hollywood hardware and model identifiers and working display scaling. Ctrl+Alt+Q cycles sizes. Set `65` for more GPU headroom or `100` for native output. Without scaling support the compositor uses native output. |
| `vrscale`       | `1.0`   | Render resolution scale of the eye images |
| `gamescale` | `auto` | How many % of the pixels VR games render. `auto`: each game starts at 70, then `q2vrdash` measures it while it runs and picks 50 to 100 for its next start: lower if it doesn't keep up, sharper if there is room or if lowering doesn't help. A number from `40` to `100` = the same for all games (`100` = off). Read when SteamVR starts. A resolution you pick for a game in SteamVR's own settings always wins. Menus, the theater screen and PC VR are not affected. With `vrscale` other than `1.0` it is off. What was measured: `/var/lib/q2/gametune/games.json` (delete it to start over). Needs `q2vraffinity` (no `noaffinity`) |
| `fov`           | `110`   | Size of the rendered view in % of Meta's own, `100` to `130`. More hides the black edges, but the picture gets a little coarser. Restart VR after changing it |
| `eyeshift`      | `0`     | Moves the two eyes' pictures together (+, toward the nose) or apart (-) by this many panel pixels (forces the copy path) |
| `compositor_tu` | `nobin,hiprio,flushall` | `TU_DEBUG` for the compositor. `flushall` prevents the right-eye black blocks (`flushpass` flushes once per render pass instead of before every draw: made for Facet, cheaper there); `nobin` (no tiled rendering) is faster for the compositor here (`-` means none) |
| `vrfacet` (`1`) | off     | SteamVR's newer "facet" renderer. On the Quest 2 it blurs the picture with colour fringes and makes head tracking glitchy; the classic renderer is the default |
| `vrdirect`      | `1`     | Outside the zero-copy path: the GPU writes frames straight into the panel buffer (`0` = old CPU copy) |
| `maxaniso`      | `4`     | Cap on SteamVR's anisotropic texture filtering (`1` to `16`; `16` = SteamVR's own). Lower is cheaper on floors seen at a shallow angle (`1` looked the same in Aurora). Read at VR start |
| `predict`       | `75`    | Head prediction, in percent of the measured turn rate. Read live |
| `hmdvel_local`  | `1`     | Turn rates of the head and controllers go to SteamVR in the device's own axes. `0` = world axes, as before desk-434 (with the head tilted, prediction then turns about a wrong axis). Read live |
| `noposert`      | off     | If the file exists, the pose reader, the driver's pose thread and the display layer's vsync, present and flip threads run at normal priority instead of real-time. Read when each starts |
| `vrwatchdog`    | off     | SteamVR's thread watchdogs back on (they abort SteamVR when a thread stalls ~5 s, e.g. under memory pressure) |
| `nozramtune`    | off     | Keep SteamOS's own zram (half of RAM) instead of zram = RAM with zstd and `swappiness` 100. The boot argument `q2_zram=<percent>` (from the locked-headset installer app) sets the size instead; `q2_zram=0` turns zram off |
| `readahead` (KB) | `128` | How much btrfs reads around a missing piece of a file. `4096` = btrfs' own value, as before desk-448: large files may load faster, but with little free memory programs push each other out. Restart to apply |
| `nopreload` | off | Don't read SteamVR's and Steam's files into memory while SteamOS starts. The list of files is `/var/lib/q2/preload`; it is written again after every start with Steam in VR |
| `noidlereclaim` | off | Don't compress the memory of idle programs when less than 1.5 GB is available (`q2shmclean`; what it did is in `/var/log/q2/shmclean.txt`) |
| `nofastwake` | off | Let idle CPU cores sleep deeply while SteamVR runs, as before desk-450: they then take up to 1 ms (6.6 ms when all sleep) to wake up, but the headset uses a little less battery and stays a little cooler. In sleep mode they always may. Takes effect within 5 s |
| `noschedtune` | off | Keep the kernel's own scheduling groups (priorities then only count inside one session, so the compositor and tracker don't go before Steam and games) and its larger write bursts. Restart to apply |
| `nogamefirst` | off | Treat a game's threads like Steam's interface and other background programs again; since desk-454 a game goes before them. Counts for games started from then on |
| `noworkerpin` | off | Let the kernel's helper threads (disk checksums, writing, freeing memory) run on the compositor's cores 6 and 7 too, and the GPU's "done" messages on slow cores. Restart to apply |
| `nontsync` | off | Don't load `ntsync` (threads of Windows games wait in the kernel instead of through `wineserver`, since desk-451). Restart to apply. For one game: launch options `PROTON_NO_NTSYNC=1 %command%` |
| `novrmem` | off | Give SteamVR's programs their 256 MB upload buffers back (over 1 GB in total). Restart SteamVR to apply |
| `posewait` | off | SteamVR starts only once Meta's tracker gives positions, after 80 s at the latest. Every start takes that much longer. Restart to apply |
| `trackrecover` | off | If Meta's tracker worked and then gave nothing for 12 s, start it again (once until reboot; tracking is gone for about half a minute). A tracker that gives nothing in its first 60 s is always started once more. Read live |
| `nosemwake` | off | Look for finished pictures of other programs 4000 times a second, as before desk-452, instead of being woken up. Restart SteamVR and Steam to apply |
| `rpmerge`       | off     | Merge the compositor's one-draw render passes (from Quest1-SteamOS). Leave it off with KGSL: it made frames much slower |
| `deskres` (`WxH`) | `1280x720` | Resolution of the desktop view ("+" in Steam) |
| `vrenv`         | none    | Shell lines sourced before SteamVR starts, to add environment variables (for profiling) |

## Controllers

| File         | What it does |
| ------------ | ------------ |
| `vrctltype`  | The controller type SteamVR sees (default `frame_controller`, the one Steam's VR interface has bindings for; `oculus_touch` for testing) |
| `ctlmodel`   | Render model prefix, `left`/`right` is appended (default `oculus_quest2_controller_`; `oculus_quest_controller_` = the Quest 1 models) |

## Steam and SteamVR

| File                   | What it does                                                                                         |
| ---------------------- | ---------------------------------------------------------------------------------------------------- |
| `headlessvr`         | Run Steam in headless gamescope instead of the OpenVR backend (flat games then have nowhere to show) |
| `nosteamframeid`     | Steam sees the Quest's real hardware. **This also unblocks firmware updaters. Don't use it.**  |
| `noframeargs`        | Start Steam without `-deckard -steamdeck -steamos3`                                                |
| `novkui`             | Steam's interface without Vulkan                                                                     |
| `vroldcef`           | Steam's interface with the old, pre-Vulkan settings                                                  |
| `nobinsem`           | Turn off the synchronisation emulation for Steam's VR panels                                         |
| `nogamelinear`       | Let the GPU driver compress the eye images games share with SteamVR (coloured lines in Proton VR games) |
| `nogamegmem`         | Let the GPU driver choose how VR games render instead of always in tiles (much slower in Beat Saber) |
| `novrweb`            | Start SteamVR's web helper (it draws the menu) on the desktop's X server instead of in its own gamescope |
| `dashmatch` (`1`)  | Steam's VR panels follow the headset frame rate (off by default since desk-350: slower compositor with a game running) |
| `nocefshm`           | Steam's VR interface draws with `-cef-use-vulkan` instead of ANGLE-Vulkan with a CPU-copy present (`q2_cefshm=0` on the kernel command line does the same) |
| `vrsysdistort` (`1`) | SteamVR `renderSystemLayerInDistortPass` on (the Steam Frame sets it). Crashes SteamVR's compositor here (desk-442) |
| `vrscanout` (`1`)    | SteamVR `enableScanoutScaling` on (the Steam Frame sets it). Restart SteamVR to apply; for testing |
| `steamsentinel`      | Give Steam the SteamOS shutdown/restart sentinel files; when Steam exits after Shut down or Restart in its power menu, run `systemctl poweroff` / `reboot`. Experimental |
| `steamwin` (`WxH`) | Size of Steam's own window in headless mode (default `960x540`)                                    |
| `steamuihz`          | Steam interface frame rate in headless mode (default 45)                                             |
| `steamvrhz`          | Steam's interface frame rate inside SteamVR (gamescope `-r`, default: as `vrhz`)                             |
| `tuprio`             | GPU priority mapping, `TU_KGSL_PRIO` (default `1,1,5,9`)                                         |
| `kms` (`0`)        | Old display path (splash framebuffer) instead of `q2kmsd`                                          |

## Games and apps

| File                | What it does                                                  |
| ------------------- | ------------------------------------------------------------- |
| `nolaunchwrap`    | Start games without `q2launchwrap` (no game logs, no fixes) |
| `gamelog`         | Proton writes a log for every game (slower; off by default since desk-446). See [PROTON.md](PROTON.md) |
| `xalia`           | Let Proton start Xalia, which makes launcher windows usable with a gamepad (needs about 50 MB next to every game). Restart Steam to apply |
| `norubyfix`       | Don't patch Proton's `ucrtbase.dll` for Ruby games          |
| `noucrtfix`       | Skip the prefix repair for Ruby games                         |
| `nonullsink`      | Don't try to add a silent sound output                        |
| `nokwinwrap`      | Desktop ("+") without the kwin wrapper                        |
| `noworn`          | Don't tell SteamVR whether the headset is worn (worn = moved in the last 60 s). Without it, SteamVR can take a head held still for "nobody there", and games lose their focus and controllers. `stayawake` includes it. Restart SteamVR to apply |
| `android_gpu_off` | Lepton keeps Valve's Android GPU files                        |
| `lepton_nopatch`  | Don't patch Lepton's start scripts                            |
| `lepton_hostnet`  | Lepton apps on the headset's own network instead of their own (old setup: no DNS inside Android) |

## Debugging

| File        | What it does                                          |
| ----------- | ----------------------------------------------------- |
| `vrprof`  | Turn on the small CPU profiler for the VR render path |
| `gltrace` | Trace Steam's OpenGL calls (slow)                     |
| `nobench` | Block the Steam interface benchmark (`sudo systemctl start q2-vrbench`; no longer runs by itself) |

## Kernel command line

These are set in the boot image (`image/build.sh` changes them with `--cmdline-set`):

| Token                   | What it does                                                   |
| ----------------------- | -------------------------------------------------------------- |
| `q2_rootdev=userdata` | SteamOS from internal storage (without it: from the USB drive) |
| `q2_wait=120`         | How long to wait for the USB drive, in seconds                 |
| `q2_ovsize=2g`        | Size of the RAM overlay on top of SteamOS                      |
| `qs_rot=270`          | Rotation of the boot log on the panels                         |
| `q2_diag=1`           | Extra diagnostics (Steam's web interface debug port and more)  |
| `loglevel=4`          | Kernel log level                                               |

## Sleep and standby

A tap on the power button (or Steam's Sleep button) switches the screen off, mutes the sound and stops Steam, SteamVR and games
until a button is pressed; the kernel stays awake. Off: `sudo rm /var/lib/q2/sleepstandby` and restart. The files above, how it
works and the experimental kernel suspend: [SLEEP.md](SLEEP.md).

If the headset does not wake, hold the power button for 8 s; from serial or SSH: `sudo q2sleep wake`, `sudo q2sleep recover`,
`sudo q2kms on`.
