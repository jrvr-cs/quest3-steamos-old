# How it works

This page is for anyone who wants to work on the port, or bring the same approach to another headset.

The short version: a small boot script prepares the hardware, starts Valve's unmodified SteamOS, and adds a few pieces that stand in for the Steam Frame hardware the Quest 2 doesn't have.

```
 Steam (VR mode) ──► gamescope (OpenVR backend) ──► SteamVR compositor + the port's Vulkan layer ──► q2kmsd ──► panels
       games ──────────┘    windows become overlays                │ draws straight into the scanout buffers
                                                                   │
 Meta tracker (stock partitions) ──► /dev/shm/q2pose, q2ctl ──► SteamVR driver (driver_q2hmd)

 Everything that draws runs on the Adreno 650 through patched Mesa (Turnip) on q2msm, a port of the
 mainline Linux drm/msm GPU driver.
```

## Boot

The boot image holds Meta's kernel, Meta's device tree and a small Alpine Linux ramdisk with the boot script, `image/src/init/init`. The script runs as the first process (PID 1) and:

1. Plays the loading animation on the panels (`q2logo`, drawing into the bootloader's splash framebuffer; the kernel log of `qscreen` waits underneath and comes back after 90 seconds or when something fails) and switches the USB-C port to host mode.
2. Finds SteamOS. With `q2_rootdev=userdata` on the kernel command line, that's the internal `userdata` partition. Otherwise it waits up to two minutes (`q2_wait`) for a USB drive whose MBR disk signature is `0x20262026`.
3. Mounts Valve's btrfs root filesystem **read-only** and puts a RAM overlay on top (`q2_ovsize`, default 2 GB). Settings and logs that need to survive a restart live in `/var/lib/q2` and `/var/log/q2`.
4. Writes the port's services and helpers into the new root (display daemon, tracking, SteamVR driver, Steam launcher, buttons, log export), unpacks the GPU driver into `/opt/q2gpu` and the kernel modules (only when the image brings new ones) and loads the Wi-Fi module.
5. Hands over to systemd. SteamVR and then Steam start by themselves. When `q2kmsd` takes over the display, the animation goes on in a display buffer of its own until SteamVR shows its first picture. The desktop appears instead if SteamVR doesn't start, on a key press or mouse click, or after 3 minutes.

The animation is `image/prebuilt/q2logo.gif`. For another one: `python tools/make_bootlogo.py picture.gif` (GIF, WebP or a still picture), then build the image.

If anything goes wrong before systemd, the USB-C port switches back to device mode, and a serial console shows up on the PC (115200 baud, any terminal program).

Most of the port lives in that one script, about 7,000 lines. The comments are tagged with the build number that added each part (`desk-NNN`), so `grep desk-301` finds everything from build 301.

## Kernel

Uses Meta's own Quest 2 kernel (4.19) with Meta's display driver (SDE `msm_drm`). The GPU runs on Qualcomm's KGSL driver, the one Quest OS uses: its draw-level preemption lets SteamVR's compositor interrupt Steam's UI work mid-way. `q2msm` (the mainline Linux `drm/msm` GPU driver ported to this kernel as a module, `kernel/q2msm/`, details in [DRM-MSM-PORT.md](DRM-MSM-PORT.md)) is still in the image: with `initcall_blacklist=kgsl_3d_init` on the command line (build with `Q2GPU_MSM=1`) the GPU runs on it instead. Kernel changes:

| Patch                                | Why                                                                                                          |
| ------------------------------------ | ------------------------------------------------------------------------------------------------------------ |
| `oculus-kernel-fixes.patch`        | Build fixes so the tree builds with AOSP clang outside Meta's build system                                   |
| `oculus-syncboss-old-driver.patch` | An older SyncBoss driver (the microcontroller behind the controllers and the IMU) that binds on firmware v59 |
| `q2-dmabuf-sync-file.patch`        | Backport of Linux 6.0's dma-buf sync-file ioctls, needed by gamescope and by Vulkan window-system code       |
| `q2-audio-*.patch`                 | The Kona sound modules build, and start without Android's PD mapper                                          |
| `q2-bt-hci-qca-ldisc.patch`        | Bluetooth (QCA6390) over the UART line discipline                                                             |
| `q2-display-vtotal.patch`          | `/sys/kernel/q2display/vtotal`: changes the panel's frame length (90 Hz ↔ 72 Hz) without a mode set           |

`config/steamos.fragment` turns on what systemd, btrfs and containers need. `CONFIG_ANDROID_PARANOID_NETWORK` must be off, or Android apps in Lepton get no network. `CONFIG_SDCARD_FS` must be off, or Android's storage daemon crashes in Lepton.

## GPU

Everything draws on the Adreno 650 through a patched Mesa in `/opt/q2gpu`: Turnip (Vulkan), freedreno (native OpenGL) and zink. The GPU kernel driver is `q2msm`; the GPU is pinned at its stock 587 MHz level.

- `patches/turnip-q2-drm.py` pairs Turnip with the display's DRM device (`card0`). With that, the normal Linux graphics stack works: GBM, EGL and GLX run through zink or freedreno, and gamescope and Xwayland can share buffers with the GPU.
- `patches/turnip-q2-async.py` adds a separate compute queue and four GPU priority levels. SteamVR's compositor gets the high-priority ring. Before this, it waited behind Steam's interface and dropped about a third of its frames.
- `patches/turnip-q2-flushpass.py` adds `TU_DEBUG=flushpass`: a full GPU cache flush at the start of every render pass. That removes the black blocks in the right eye (stale data in the second eye's pass) at no measurable cost. The default is still `flushall` (before every draw).
- `patches/turnip-q2-querysleep.py`: waiting for query results (the compositor reads its GPU timestamps every frame) sleeps in 100 µs steps instead of busy-polling. The compositor's render thread went from about 65 % of a big core to about 20 %.
- `patches/turnip-q2-syncmerge.py`: a submit that has to wait for several fences at once works. Before this, Proton VR games crashed in `vkQueueSubmit2` (Beat Saber, a few seconds after its start). It also stops games from rebuilding their window's swapchain over and over, which left about 800 MB of dead buffers in SteamVR's compositor.

The compositor renders without tiling (`nobin`): tiled rendering was measured slower for its work (OneShot's theater view 14.3 ms per frame instead of 12.0).

Programs get the driver through `VK_ICD_FILENAMES` and `LD_LIBRARY_PATH`. A program started without them finds no working GPU. That's worth checking first whenever something falls back to software drawing.

## Display

`q2kmsd` (`q2kms serve`) owns the display. It keeps the panel timing the bootloader set up (432 × 4916 lines = 90 Hz) and page-flips four scanout buffers onto the two panel planes. Both eyes sit stacked in one buffer smaller than the panel (1536×2928 at the 80 % setting), and the display engine scales it up for free. Outside VR, `q2display` draws a lens-corrected flat desktop the same way. Only the buffers of whoever has the panel exist: when SteamVR takes over, the desktop lets go of its own (112 MB) and gets new ones afterwards.

`/sys/kernel/q2display/vtotal` (kernel patch) can lengthen the vertical blanking for 72 Hz (6145 lines). The display engine then runs at 72.0 Hz, but the panel shows garbage, so it is experimental and off.

## SteamVR

SteamVR runs unmodified from the SteamOS image. Three pieces make it work on the Quest 2:

- **`driver_q2hmd.so`** (`image/src/hmd/`) is the SteamVR driver. It provides the headset (display, Meta's lens model with chromatic correction, IPD) and the two Touch controllers. It reads the poses at 500 Hz from shared memory (a real-time thread on a fixed 2 ms grid) and passes the pose age and velocities on, so SteamVR predicts from the pose's real time. Turn rates are given in the device's own axes.
- **`libq2vrdisplay.so`** (`image/src/layer/`) is a Vulkan layer loaded by the compositor and by Steam:
  - The compositor wants a real display (`VK_KHR_display`, "direct mode"). The layer provides one. Its swapchain images *are* `q2kmsd`'s scanout buffers (linear images on the same dma-bufs), so a present is just a cache flush and a page-flip request. If that can't be used, the frame is copied into a scanout buffer on the GPU instead.
  - It produces the compositor's vsync: ticks locked to the real page-flip times, `vblead` ahead of the panel refresh, so the compositor finishes in time for the refresh it aims at. SteamVR then predicts the head pose `photonms` past the tick.
  - The buffer that was on the panel is kept back for one more flip, because the display engine still reads its lower (right-eye) half after the flip.
  - Cross-process timeline semaphores (Steam's VR panels, the pictures of games) are emulated through shared memory. Whoever finishes a picture wakes the others up through `/dev/shm/q2sembell` (since desk-452).
  - An experimental timewarp (`tw` = 1) can re-aim each finished frame at the newest head pose with a compute shader (`q2warp.comp`); it is off by default because it resamples the picture.
- **Compositor tuning:** the classic renderer, no tiling, its own high-priority GPU ring and the two fastest CPU cores (6 and 7).

SteamVR is also set as the OpenXR runtime, like the Frame does it.

## Tracking

The Quest 2 has no Linux tracking stack, so it runs Meta's. `q2island` attaches the headset's Android partitions **read-only** and starts Meta's tracking services in a small sandbox. That needs a preload shim for logging, SELinux and Android properties, plus stand-ins for two Meta system services. `q2metapose` copies the poses into `/dev/shm/q2pose`, and `q2ctlinput` reads buttons, sticks and triggers from the SyncBoss data stream into `/dev/shm/q2ctl`. The byte layouts are in `tracking-kit/README.txt`.

The first tracking attempt used the four tracking cameras directly: `q2camd` for capture, `q2blobs` for the controller LEDs, `q2ctltrack` for pose. It's still in the image but not started, because Meta's tracker works better.

## Steam

Steam is started the way the Steam Frame starts it:

1. **`q2steamns`** gives Steam its own mount namespace. In it, the device tree reports Frame hardware, so Steam takes its Frame code paths, and **every firmware updater is replaced by a program that does nothing**.
2. **gamescope** runs with its OpenVR backend: `--backend openvr --vr-overlay-key valve.steam.gamepadui.fallback --vr-app-overlay-key valve.steam.desktopgame ...`. Steam's interface and every flat game window become SteamVR overlays. Don't add `--allow-deferred-backend`: here gamescope starts after SteamVR, and that option makes it abort.
3. **Steam** runs with `-gamepadui -vrgamepadui -deckard -steamdeck -steamos3 -cef-force-gpu -cef-use-vulkan`. Its web interface draws with Vulkan on the GPU (ANGLE). The log line "Disabling GPU acceleration due to runtime detect" is harmless.

CPU placement: Steam on cores 0–5, its web interface on 2–6, and the SteamVR compositor on 6–7, where it goes first. The kernel's helper threads stay off 6–7, and idle cores only doze while SteamVR runs, so they wake up at once. Games run on 2–7, their three busiest threads on 4–7. VR games render only as many pixels as they can keep up with; that is measured per game (`gamescale` in [SETTINGS.md](SETTINGS.md)). On the Quest 2, cores 0–3 are the slow ones, 4–6 the big ones, and 7 the fastest.

Every game goes through `q2launchwrap`. It removes the port's layer settings from the game's environment, applies the Proton fixes and saves the game's Proton log ([PROTON.md](PROTON.md)).

## Buttons, sound, power

- `q2buttons`: the volume keys change PipeWire's volume, holding both for 2 seconds starts the log export, pressing both briefly opens or closes the SteamVR menu, and a tap on the power key sleeps. Where sleep is switched off, the tap opens or closes the SteamVR menu; outside VR it opens Steam's power menu. systemd-logind no longer acts on the power key.
- **Power menu:** holding the power key for 2 seconds opens SteamVR menu / Shut down / Restart / Cancel in the headset. `q2vrdash` draws it as a SteamVR overlay; `q2buttons` asks for it through `/run/q2req`. Outside VR, Steam's own power menu opens.
- **Forced power-off:** at 8 seconds `q2buttons` turns the LED red, syncs, remounts read-only and powers off through the kernel, without systemd. The service has no default dependencies, so this also works while a normal shutdown hangs.
- **SteamVR menu:** the Oculus and Menu buttons go to SteamVR as its system button. If the menu has not opened or closed 0.8 seconds later, `q2vrdash` does it through `IVROverlay::ShowDashboard`. Both volume keys pressed together and the power menu's first tile always use that call, so they also work without controllers (with SteamVR stopped, the volume keys start it). `q2vrdash` then checks that the menu is there: after 1.5 seconds it asks for Steam's own overlays by name, and if that fails too it logs whether Steam is running and in which mode (`dashboard does NOT open: ...`), and starts Steam if it is not running.
- **Plugging in a cable:** any cable with power switches the headset on, that is the hardware. The boot script asks first thing what started it (`androidboot.mode=charger` from the bootloader, else the power chip's reason) and after a cable only charges: `q2charge` shows the battery for 5 s, and again when the power button is tapped; holding the button for 1.5 s starts SteamOS; unplugged, it switches off. The LED shows the level all along. A restart with a cable plugged in boots normally. `q2_boot_charger_os=1` on the kernel command line: a cable starts SteamOS.
- **Staying off:** a charger powers the headset on again, and so does a kernel crash during the shutdown. Every deliberate power-off leaves `/var/lib/q2/off-marker` as it begins. If anything but the power button then starts the headset, the boot script only charges (dark, LED on) until the button is pressed, and switches off without a charger. It reads the reason from the PMIC with the power button (pm8150; the headset has three).
- **No controllers:** while the dashboard or the power menu is open and no controller is on, a dot marks the centre of the view and a tap on a volume key clicks there. Holding the key still changes the volume.
- **Vibration:** SteamVR tells the driver, the driver writes into the pipe `/dev/shm/q2haptic`, and `q2haptics` gives it to Meta's tracking service through Meta's own client library, inside the tracker's Android root. Nothing talks to the controllers' firmware.
- **Microphone:** `q2audio` sets Horizon OS's microphone path and adds it to PipeWire as `Quest2-Microphone`.
- **LED:** orange while charging, green from 90 %, red at 10 % and below, otherwise off (the colours in Quest OS's `framework-res`).
- **Sleep:** a tap on the power button or Steam's Sleep button runs `q2sleep` through `systemd-suspend.service`: display planes and backlight off, sound muted, Steam, SteamVR and games stopped (`SIGSTOP`), GPU allowed to power down, kernel awake ([SLEEP.md](SLEEP.md)). A real kernel suspend (`allowsuspend`) is an unverified experiment. Meanwhile a button press only wakes the headset; `q2buttons` sees that from `q2sleep`'s process ID in `/run/q2sleep/ignore`. The forced power-off keeps working.
- **Slot repair:** `fastboot flash boot_a` clears the slot's priority in the partition table, and the headset may then stay in fastboot. The 2.10 images restore it at every start with `q2gptfix_boot_a`, which writes only that field.
- Sound: the speakers run through the Kona sound modules (`q2audio.tar.gz`), with the audio DSP's firmware read from the headset's own partitions.

## Camera and Touch capture controls

The image packs the Quest panel/camera helpers via `tools/q2apps_bundle.py`; `init` unpacks them to `/usr/lib/q2apps`, enables `q2-touch-tools` and `q2-scanout`, and `q2vrtest` starts/stops `q2-panel` with SteamVR, unless a hand installation already exists in `/opt/q2apps`. `q2-scanout` serves single-eye frames, `q2-touch-tools` watches `/dev/shm/q2ctl` for the Touch shortcuts and `q2-panel` draws the Camera page and its Capture buttons setting. Defaults are **Right grip + A** for a screenshot and **Right grip + B** to start/stop recording; the chosen chords are saved in `~/.config/q2-capture-bindings.json`. The bundle's `q2-settings` and `q2-apk` root request services are not enabled on PBR, so the Settings page and APK launcher are inert there. The panel and capture pages need `python3-cairo`, Noto Sans and `ffmpeg` in the SteamOS rootfs.

## PC VR (USB cable)

With `/var/lib/q2/pcvr`, `q2pcvr` adds a network link to the USB gadget and has Steam stream SteamVR from the PC with Valve's own client (`vrlink`), which runs as an app inside the headset's SteamVR. `libq2vdec.so` translates between the mainline video decoder interface that client expects and Qualcomm's `msm_vidc`. The parts and what was tested: [PCVR.md](PCVR.md).

## Apps from Discover

Flatpak lets a user load the app list and install only from a login session at the device. The port's desktop runs without one, so Discover stayed empty. A polkit rule (`49-q2-flatpak.rules`) gives the user `steamos` those rights, and `q2-flatpak.service` adds Flathub if it is missing.

## Android apps (Lepton)

Lepton is Valve's Android container (rootless podman). For it, the port adds `fuse-overlayfs` 1.18 (the 2.x Rust version needs `openat2`, which kernel 4.19 doesn't have), user access to `/dev/ashmem`, and the GPU as `/dev/kgsl-3d0` inside the container. It also swaps in a GPU driver built for Android (the originals are kept as `*.valve`).

The changes that get Steam-launched apps running:

- **Own network, as on the Steam Frame.** Containers use Lepton's own pasta network (a real `eth0`, DNS forwarded), so Android has internet. SteamVR's IPC sockets are abstract Unix sockets, which only exist inside one network namespace, so `q2vrrelay` (started for each container by `q2leptonlog`) mirrors them into the container: the three stream pipes (`SteamVR_Namespace`, `VR_ServerPipe_<pid>`, `VR_CompositorPipe_<pid>`) and, in both directions, the short-lived datagram sockets SteamVR hands textures and semaphores over with (`@fd-srv-<id>`). New handover sockets are found the moment they are bound (a kprobe on `unix_bind`) and mirrored before the message naming them is forwarded. The old shared network: `/var/lib/q2/lepton_hostnet`.
- **Install without adb.** Steam-launched apps are copied into the container and installed with Android's own `pm install`. Apps launched any other way use Lepton's adb path and are unsupported.
- **Re-bake after an update.** When Steam updates an app, Lepton rebuilds its container data (VRChat had no `base.apk` after an update until this).
- **Shared semaphores.** SteamVR's client imports the compositor's timeline semaphores as `OPAQUE_FD`, which the Android Turnip on KGSL didn't support (VRChat crashed at address 0). `patches/turnip-q2-ssem.py` emulates them with the same shared-memory counter the port's Linux layer uses.
- **Normal boot mode.** Android reads `androidboot.mode` from `/proc/cmdline`. After a power-on with USB plugged in, the bootloader passes `charger`, and Android stopped before starting its app framework. Containers get a copy of the command line with the mode set to `normal` (`/var/lib/q2/lepton-cmdline`).
- **Game at normal priority.** Android's own services run at low CPU priority so they can't freeze the headset; the game's process and threads stay at normal priority.
- **Controller grip pose.** SteamVR's generated OpenXR bindings use `/pose/grip`, which the Frame controller profile lacks. The VR start writes a copy of the profile with it added.
- **Quest APKs** (experimental, `tools/q2apps`, not in the image). `apk.py` starts a local APK through Lepton with the real headset name, SteamVR's OpenXR loader and a small OpenXR layer (`image/src/questapk`) for what Meta's plug-in expects of the runtime. The hooks in Lepton's scripts do nothing for apps that Steam starts.

Controller positions reach Android apps since the driver reports no yaw drift while Meta's tracker drives a hand (SteamVR's OpenXR client withholds the position otherwise). VRChat runs in VR and online; Open Brush runs at 72 fps.
