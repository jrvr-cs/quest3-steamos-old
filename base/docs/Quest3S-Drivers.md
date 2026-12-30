# Quest 3S: what works

Updated 2026-12-30. Own kernel 5.10.252 (`build-quest3s-kernel.yml`) and SteamOS 0.5.12, started from RAM with the disk on the PC. Nothing on the headset was written.

- **Works**: measured on the headset, the result is in the table.
- **Partly**: the driver runs and something was measured, but a part is missing or wrong.
- **Loads only**: the driver found its hardware. Nobody has seen it do its job yet.
- **Not supported**: tried and failed, or left out on purpose.

The checklist with everything from start to sleep, and the test for it: [Quest3S-Acceptance.md](Quest3S-Acceptance.md).

## Hardware

| Part | State | What was measured, what is missing | Needs |
| --- | --- | --- | --- |
| GPU, Vulkan | Works | Vulkan 1.4 on "Turnip Adreno (TM) 740v3"; memory shared with the CPU reads back right | `msm_kgsl`, `gpucc-anorak`, `a740v3_*`, `gmu_gen70200.bin`, the port's Mesa |
| GPU, OpenGL ES | Works | OpenGL ES 3.2 through zink. glmark2 at 5120x2560, off screen: score 221 in the RAM test, 195 in SteamOS at 11 % battery (the reason for the difference was not looked for). **Pictures checked**: meshes with textures and light, 4x MSAA, transparency, long shader maths and a compute shader match a PC graphics card; at most 0.21 % of the pixels differ visibly, the compute results are identical (`tools/q3s_gpucompare.py`). `glmark2 --validate` is no use here: it compares fixed pixels of an 800x600 picture, and on this screen it always draws full size, so it reports failures | same |
| GPU and display sharing buffers | Works | GBM buffers accepted by the display driver (PRIME, ADDFB2) | same |
| GPU sync files | Works | `q2gputest`: all 11 checks pass, also export and import of sync files | `q3s-dmabuf-sync-file.patch` |
| Screen | Works | GPU picture for 12 s: 1082 frames, 90.00 per second, none late. Needs two planes. The SteamOS desktop was seen through the lenses. Its frame pacing was not measured | `msm_drm` with the panel name as option |
| Rotation | Works | 270 degrees; text confirmed upright through both lenses | |
| Lens correction | Partly | Meta's own formula and numbers for the 3S (same as the Quest 2's). The picture follows the lens slider: its sensor is read once a second and put on the straight line through this headset's own three points (the points fit within 0.07 mm). Moved by a person from end to end: the picture followed from 68.0 to 58.0 mm and back. Not confirmed by eye | `ak09973`; copies of `/persist/IPD_*` in `/var/lib/q3s/ipdcal` |
| 72/80/96/100/120 Hz | Works | Switched while the desktop was running, 4 s each: 72.015, 80.010, 96.000, 99.991 and 119.977 Hz, gaps between pictures even to 0.01 ms, no underruns, then back to 90. Not looked at through the lenses, and the desktop itself still draws at most 90 | `q3skms hz 120`; measured with `tools/q3s_rates.py` |
| GPU clock and heat | Works | 285 MHz with a light picture, 690 MHz under load in the RAM test, 55 °C at most. SteamOS stopped at 545 MHz (the Quest 2's limit); now it goes to 690 MHz too, the top of Meta's own table for the 3S. Full load in SteamOS for 50 s, desktop off: 690 MHz for 23 of 39 readings, 599 MHz for the other 16, 87 % busy, chip 55.9 °C, outside 35.2 °C, at most 1.98 A from the battery, no GPU fault. Full load for 5 minutes (three glmark2 scenes, cooler start): 690 MHz in 222 of 223 readings, 92 % busy, GPU 61.7 °C, outside 35.2 °C, at most 2.26 A, no fault, no memory left behind. Afterwards the GPU is really off: both its power rails and its clocks have no user, and the battery charges again. The kernel says "Waiting for the active count to become 0" now and then (11 times in a run with many GPU programs); nothing went wrong with it, the reason is not known | `q3s_gpudcvs=1`; without it the port pins one speed and the GPU never sleeps |
| CPU clock | Works | `schedutil` changes the speed (691 MHz to 2.05 and 2.36 GHz). The kernel starts with `performance`: 74 °C with Steam open | `quest3s/hardware.sh` |
| Fan | Works | Levels 0-5, 3000-4400 rpm. It speeds up by 150 rpm a second. The kernel sets the level by itself: from 35 °C on the outside or at the battery, 60 °C at the GPU | `pwm-tach-fan` |
| Heat protection | Works | The kernel slows the chip down from 89 °C. Quest OS also shuts down at 60 °C outside, 65 °C at the battery, 115 °C at the chip, with a program SteamOS does not have; `quest3s/disk-watch.sh` now restarts the headset at the same values. The three sensors answer (41, 38 and 66 °C with Steam running); tested in SteamOS with a made-up outside temperature (2026-12-29): 59 °C for 8 s changed nothing, 61 °C restarted the headset after 4 s and Quest OS came up. Not tested: the battery and chip sensors, and real heat | thermal zones `surf-virt-usr`, `batt-virt-usr`, `soc-usr` |
| Battery level | Works | Level, temperature, current, charge cycles | `bq27z561` |
| Charging | Partly | With the 500 mA a PC gives, a quiet desktop almost holds the level (-58 mA), Steam loses about 1.4 A. A stronger charger was not tried | `qti_battery_charger_main`, `adsp.*`, `quest3s/hardware.sh` |
| USB-C, device mode | Works | Serial console and network to the PC at once: 14 MB/s on a USB 2 cable, checksum right | `dwc3-msm` |
| USB-C, host mode | Not tested | Type-C port 0 appears | |
| Wi-Fi | Works | WPA2, 2.4 GHz: 192.7 Mbit/s link, no packet lost, 5 to 10 MB/s from the internet, also while Bluetooth searches. The first connection after a start only works while Bluetooth's half of the chip is off (`quest3s/hardware.sh` does that). The address is made up once and kept in `/var/lib/q3s/wlan_mac.bin`; it is not the one Quest OS uses | `cnss2`, `wlan`, `qca6490` files, `fs_ready` |
| Bluetooth | Partly | Firmware loads, a search finds 8 devices, also with Wi-Fi on. Its address was the same in every headset (`00:00:00:00:5A:AD`); `hardware.sh` now makes one from Wi-Fi's kept address. Nothing paired yet | `btpower`, `q3s-bluetooth-qca6490.patch`, `qca/htbtfw21.tlv` and `htnv21.bin` (the `hp` files) |
| Speakers | Works | SteamOS's sound comes out: two tones through PipeWire, 6 s each, no buffer refused, and heard by ear. At most 10 % loud on purpose: the stream that measures the speakers' heat is not set up | ADSP; a small Android root with `libagm`, `audioadsprpcd`, `pd-mapper`; `quest3s/q3stone.c`, `quest3s/sound.sh` |
| Microphones | Not supported | Their power switch belongs to the TrustZone app `sensorlock`, which does not load outside Quest OS. Left alone on purpose | |
| Head motion sensor | Works | 792 of 800 samples a second in Meta's tracker; 490 a second and 1.003 g at rest with our own reader. Closed by Meta's service, the SyncBoss goes to sleep in 67 ms | `meta_swd`, `syncboss_*`, `transaction_length` 248 |
| Controllers | Works | Both connect by themselves. Motion: 500 samples a second in Meta's tracker, all on time, 3.3 ms old. Vibration felt in both, measured in the right one (0.002 g at rest, 0.096 g during the second that was asked for). All buttons, triggers, grips and sticks of both tried by a person. Position: a person moved both in front of the cameras (2026-12-29): left 25 cm, right 26 cm. SteamVR shows its own model of the 3S's controllers (`oculus_quest_plus_controller_`, swapped in by `pack_ramtest.py` for the 3S only; it has the same grip and aim points as the Quest 2's): seen in both hands in a picture read from the panel's memory, with made-up positions, 2026-12-29 | see "Meta's tracking" |
| Cameras (6) | Partly, **with sudden restarts** (below) | The four tracking cameras (`og0ve1b`) deliver pictures: 46 a second each, no picture lost, brightness controlled, judged "good" by Meta's tracker. The two colour cameras (`imx471`, 2328x1748) deliver 60 a second for a minute with `quest3s/q3camera.c`, next to the tracking: all 18 buffers filled, two different views, colour, changing. Judged by numbers only, nobody has looked at a picture. Missing: ordinary Linux programs see no camera, everything goes through Meta's services; the SyncBoss starts the cameras, not Linux | `camera`, Meta's services |
| Video decoder | Works | H.264, HEVC, VP9 and AV1, 1280x720: 60 of 60 pictures each, bit for bit the same as in software (`quest3s/q3video.c`). The same with 3840x2160 in H.264, HEVC and VP9, and in 10 bit in HEVC, VP9 and AV1. Speed not measured. It takes only dma-buf memory, so ffmpeg and GStreamer cannot use it as they are | `msm_video`, `vpu33_4v` |
| Video encoder | Works | H.264 and HEVC, 1280x720: 60 pictures in, 60 out, 48.6 and 48.7 dB from the original (`quest3s/q3video.c`). Its output has to run before the first picture, or its firmware crashes (the driver recovers) | same |
| Buttons | Works | Power, volume up, volume down and the extra button (key 227), all pressed by a person in `/opt/q3s/check` (`quest3s/check.py`). Volume changes, a tap on power is standby, the extra button recenters (`quest3s/wear.py`; pressed by the test program, not yet by a person). Not tried: holding power for 8 s | `pmic_pwrkey`, `pmic_resin`, `gpio-keys` |
| Standby | Works | A tap on the power button, or 5 to 7 minutes lying still: screen, sound, Steam and Wi-Fi off after 1 s. Power, volume up, volume down or picking it up bring it back in 1.5 to 2.6 s, with Wi-Fi after 5 s and the sound as before (2026-12-29). The kernel stays awake, so the disk on the PC is safe. Not tried: how much it saves, the kernel's deep sleep (off on purpose) | `q3ssleep`, `quest3s/wear.py` |
| Light sensor | Works | `quest3s/light.py` reads all six colour channels, two readings within 2 %. Not compared with a light meter; nothing uses it yet | `vd6281_adapter` |
| ADSP, CDSP | Works | Both report "running"; the ADSP restarts cleanly | their firmware |
| Built-in storage | Partly | Read at 1.1 GB/s (the PC's disk over the cable: 40 MB/s). Never written. SteamOS from the PC leaves the driver out; with `--storage` it is loaded and all 97 disks and partitions are locked (a write got "not permitted", 2026-12-29). See "SteamOS without a PC" | `ufs_qcom` |
| Head tracking | Partly | Meta's tracker gives the head's rotation 790 times a second to the file SteamVR's driver reads. SteamVR uses it (0.5 ms old on average, 4 ms at most) and says "6DoF", and the position moves: carried 26 cm by a person, Meta's log says 6DoF. Known movements in every direction, written in the tracker's place, arrive in a SteamVR program at most 0.3° and 2.2 mm off (`quest3s/accept.py path`). Recentering: menu button held 1.2 s, the extra button, or the first time it is put on; the port has none with Meta's tracker, so `metapose.c` got it (`-DQ3S`). Not looked at in SteamVR while a person moves. It starts and stops with SteamVR. Costs a third of one CPU core and 455 MB | `quest3s/island-inner.sh`, `quest3s/pack_island.py` |

## SteamOS

| Part | State | What was measured, what is missing |
| --- | --- | --- |
| Start from RAM, disk on the PC | Works | systemd, network, sound server; the disk can be written, changes stay in a file on the PC |
| Desktop on the GPU | Works | OpenGL 4.6 through zink on Turnip; the picture goes to the screen without a copy. Steam's pictures skip the CPU completely: gamescope and the lens warp share the same memory, 89.9 a second, slowest 1 % 68.5, longest wait 22 ms. A window on top and the window on the PC still go through Xvfb (switching tested). `glxgears` in a window: 85 pictures a second on the panel, seen in a screenshot. Until 2026-12-29 such windows stayed black: with `GALLIUM_DRIVER=zink` this Mesa draws the frame and drops it, with `MESA_LOADER_DRIVER_OVERRIDE=zink MESA_VK_WSI_DEBUG=sw` it arrives |
| Steam | Partly | Sign-in screen on the headset. Not signed in, no game started. All on the GPU: 89.9 pictures a second on the desktop, before 21.7 (`docs/Continue-Here.md`) |
| gamescope | Works | Off screen, 1920x1080: `glxgears` 90 frames a second, `vkcube` starts. As a window on the desktop, with Steam in it: 90 a second, its pictures go straight to the lens warp (`quest3s/q3sdirect.c`). gamescope driving the panel by itself, without the desktop, is not done: `q3skms` owns the screen |
| The screen path for SteamVR | Works | The port's Vulkan layer gives programs the panel as a display. `vkcube --wsi display`, 1920x3664: 900 pictures, 89.8 a second, 894 of 899 exactly one refresh apart, no CPU copy. SteamVR draws smaller pictures and the display engine scales them up. The desktop comes back afterwards |
| Wayland programs | Works | `vkcube-wayland` in gamescope (off screen): 3 starts of 3 drew all 600 pictures, 90.2 a second, longest gap 43 ms at the start. SteamOS's own Vulkan layer for gamescope (3.16.30) let it hang or crash after 5 to 8 pictures; the image brings the layer of gamescope 3.17.4 (`docs/BUILDING.md`). X11 programs still work with it: 900 pictures with 8 changes of resolution, but Steam's desktop screen is black with it. So it is only used where it is asked for: `VK_IMPLICIT_LAYER_PATH=/opt/q3s/vulkan/wayland <program>` (tried again 2026-12-29: all 600 pictures; without it, stuck after 8) |
| SteamVR | Partly | SteamOS starts straight in it: running 33 s after the kernel, Steam in it after 47 s (2026-12-29). Off: `touch /var/lib/q3s/noautostart`. Also starts from the desktop (`q3svr start`, Ctrl+Alt+V, or Steam), shows Steam's VR pages and the 3S's controllers, and stops cleanly. 90 Hz, 1536x2928 scaled to the panel: 19693 pictures in 220 s took one refresh, 31 took two, none longer; 58 to 60 °C, about -1.8 A. **Each eye has its own picture** (read from the panel's memory): a test board red for the left and blue for the right eye was red only in the left half and blue only in the right, and a board at 0.5 m is 33.5 px further towards the nose in both eyes than one at 1 m (32 expected at the slider's 68 mm). `hello_xr` (OpenXR, Vulkan) draws its cubes in it at 88 to 89 a second. Not tested: signed in, a Steam game, and nobody looked through the lenses at it |

## adb

Works since 2026-12-29 while SteamOS runs from the PC: SteamOS's own `adbd` (`q3s-adb.service`), over the network of the USB cable. From the PC, with `tools/q3s_serve.py` running:

    python tools/q3s_adb.py shell
    python tools/q3s_adb.py push FILE /home/steamos/
    python tools/q3s_adb.py screen picture.png

- Tried: a shell as `steamos` and, after `root`, as root; exit codes; 60 MB there and back, identical, 34 and 37 MB/s; a picture of the desktop with and without the window on the PC.
- **It asks nobody for a key**, and the headset can have a public IPv6 address on Wi-Fi. So `adb.sh net` closes port 5555 in both firewalls to everything but `usb0` first, and `adbd` does not start if that fails. Tried from the PC over Wi-Fi: no answer on IPv4 and IPv6.
- `screen` shows the desktop, not SteamVR's picture.
- `adb devices` may forget the headset when another program (Unity, SideQuest) restarts adb's server. `q3s_adb.py` connects again every time.

## SteamOS without a PC

Prepared on 2026-12-29 and **not installed yet**. Installing erases Quest OS's apps and data (the partition `userdata`, 109 GB). `quest3s/storage.sh` does all the writing, and only to `userdata` and the active boot partition; Linux has every other one locked.

| Step | Image | What it does | State |
| --- | --- | --- | --- |
| 1 | `--storage look` | SteamOS from the PC, storage readable, everything locked | Tried: starts, `boot_b` is byte for byte the stock `boot.img` |
| 2 | `--storage copy` | Copies the PC's disk to `userdata` and compares it (about 9 minutes), then the boot menu | Tested on made-up files only |
| 3 | `--storage run`, with `fastboot boot` | SteamOS from the headset, no PC, no time limit. Nothing is flashed yet: a restart is Quest OS again, which may want to erase `userdata` | Not tried |
| 4 | `/opt/q3s/storage boot FILE`, in SteamOS | Writes that image to `boot_b` and compares it; the old one goes back if that fails | Tested on made-up files only |

- **Not with `fastboot flash`** in step 4: it takes the slot's "successful" mark away (bootloader function at `0x691e4`). Without it the bootloader counts starts down from 7 and then gives the slot up. The same happened on the Quest 2.
- **The disk is copied, not made new.** SteamOS's `mkfs.btrfs` 6.19 makes a disk that this kernel cannot mount for writing (`block-group-tree`, tried in memory). `q2install` would have done that.
- The image has to fit into 96 MB: its last archive is packed with zstd (94 MB). The kernel has no xz.
- Without a PC, heat (the limits above) and an empty battery (2 %) switch the headset off instead of restarting it.
- **Way back:** `fastboot flash boot_b` with the stock `boot.img` of the installed firmware, then "Factory data reset" in recovery.
- **adb** as a normal USB device (`quest3s/adb.sh pre` and `on`): not tried yet. With the PC's disk it works another way, see "adb".

## Names

On the 3S everything the port calls `q2...` is called `q3s...` (`q2steam` is `q3ssteam`, `/var/lib/q2` is `/var/lib/q3s`), and "Quest 2" in its texts is "Quest 3S". `rename()` in `quest3s/pack_ramtest.py` does it while it packs the image, so the port's files in this repository stay as they are for the Quest 2. A name stays `q2` when a compiled program contains it (`/opt/q2...`, `/dev/shm/q2...`, four files in `/run`, the driver `q2hmd`, the layer `q2vrdisplay`), when it marks or backs up a file of SteamOS that the port changed (`.q2orig`, `# q2:`, `# Quest 2 port`), and in capitals (`Q2VR_LAYER`). `/var/lib/q2`, `/var/log/q2` and `/usr/share/q2vr` are links to the new folders, for the same programs. A disk with the old names is moved over at its first start. An image from before the rename must not be started on that disk afterwards: both sets of services would run.

## Meta's tracking

`quest3s/pack_island.py` packs 641 files, nearly all from the headset's own firmware (353 MB, 154 MB packed) with the start script; how to build it: `docs/BUILDING.md`. On the headset:

```
mkdir -p /opt/q3s/meta && tar -xzf q3s-meta.tar.gz -C /opt/q3s/meta
bash /opt/q3s/meta/island-inner.sh         # 75 s test with a report
bash /opt/q3s/meta/island-inner.sh live    # runs until: systemctl stop q3s-meta
```

Logs: `/var/log/q3s/island-<date>` (`run.txt` first), the pose: `/var/log/q3s/metapose.txt`, buttons: `ctlinput.txt`, vibration: `vibration.log`. It starts and stops with SteamVR.

What it took on a 3S, in the order it failed:

- The sensors service crashed in `camera.qcom.so`: it needs `com.qti.settings.halliday.so`.
- The tracker needs the headset's calibration, the `IMemoryBrokerService` entry of `/system_ext`, and the models in `/odm/etc` with their links in `/system/etc`.
- The cameras stayed off until `trackingfidelityservice` ran: it tells the tracker what to track. It needs libraries from the `art`, `i18n` and `os.statsd` APEXes.
- The pose reader in the USB image is too old for this version; the one in `image/prebuilt/island` finds the pose.
- The hands are numbered 0 = right, 1 = left (the Quest 2 has it the other way round).
- Nothing a controller sent reached the tracker: `libsyncboss.so` drops it until it has compared the controller's firmware with Meta's update file, and that file is left out on purpose. The preload library now lets it through (`syncboss_init` in `shim.c`), but only after the headset's own firmware check has passed. The controller has exactly the version of this Quest OS build (210.21.65535); `run.txt` warns about any other. The sensors service still lists it as "update-required"; all update blocks stay.
- A controller packet's parts start at byte 20 (Quest 2: 24), their length has 6 bits and their type a sixth bit. The driver puts 12 bytes before each packet, and one `read()` can return several.

- **Sudden restarts (2026-12-29): two causes, one found.**
  - Found: the drive of the PC, which holds SteamOS's disk, stood still for 56 s (Windows event Ntfs 147 at the same time; 41 GB of 1862 were free). The headset restarted itself after 40 s without an answer, as planned. The limit is now 90 s (`q3nbd.c`). Run `1818`, 1298 s.
  - Not proven: three runs before it ended after 504, 965 and 2172 s, with data arriving until 0.8 and 1.5 s before the end, so the PC was not it. In those, one of Meta's programs (the tracker's "Color OCal", a check of the colour cameras' calibration) switched both colour cameras on for 1.3 s every 21 s. Nothing in SteamOS uses that, and `persist.vendor.ovr.tracking.ocal.rgb=0` in `island-inner.sh` now stops it. A match in time, not a proof.
  - With the colour cameras off: 2838 s with the tracking running and the picture off (nobody wearing it), ended on purpose, no restart (2026-12-29, run `2114`). In the three runs that restarted the picture was on.
  - With the picture on, the colour cameras off and SteamVR drawing 90 a second: 2430 s, no restart (run `2255`). All three earlier ones came sooner.
  - It was not a Linux panic (`panic=10` waits 10 s), the power button or the battery: the power chip logs "Reset Trigger: PS_HOLD", a reset by software or firmware. No message was left: a restart clears the memory where the kernel keeps them (`pstore` is always empty).
- **The head stayed frozen for 31 s after every start.** The tracker asks three times for a Meta program that does not run here and waits 10 s each time. `pack_island.py` changes that wait to 128 ms in `libripcclient.oculus.so`: 9 s from the tracker's start to 6DoF.
- The colour cameras ended the sensors service: `libqmcl.so` (exposure, white balance) and `libcamxtintlessalgo.so` (lens shading) were missing.
- The second controller had no position when it woke up later than the first: `check_late()` in `island_fix_2_10_rev2/v14/host.c` stopped after the first one. And whichever has just woken up can be left out ("Could not load factory calibration"): the tracker asks for its calibration only once. `again()` in `island-inner.sh` announces it again every 8 s until the tracker has it.
- `q3camera` stopped with "Failed to clone native_handle": our own `native_handle_clone()` in `shim.c` looked for libcutils where it was not.

**Colour cameras.** While `island-inner.sh live` or SteamVR runs, this asks for their pictures for 10 s and counts them; it saves nothing:

```
. /opt/q3s/meta/q2/paths
nsenter -t $(pgrep -f 'bin/hw/vendor.oculus.hardware.sensors@1.0-service' | head -1) -m /usr/bin/env -i PATH=/system/bin LD_PRELOAD=/q2/libq2island.so \
  ANDROID_ROOT=/system ANDROID_DATA=/data LD_LIBRARY_PATH=$SYSTEM /usr/bin/chroot /run/q3s-island /q2/q3camera 10
```

**Calibration.** Copy these files, one by one and read-only, from the headset's `/persist` to the same place under `/opt/q3s/persist`. Nothing from `/persist/data` or `/persist/certificates`: those hold keys.

- `calibration/`: `camera_calibration.json`, `imu_calibration.json`, `rgb_calibration.json`, `af_calibration.json`; if there: `dtof_calibration.bin`, `proj_backscatter_limits.txt`, `online/online_calibration.json`
- `pulsar/pulsar_host_address.bin`, if there
- `IPD_MIN`, `IPD_MID`, `IPD_MAX`, `IPD_MIN_ADC`, `IPD_MID_ADC`, `IPD_MAX_ADC`

Where they come from: the RAM test image (stock kernel) with `/persist` mounted read-only from a write-protected `/dev/sda2`; its checksum was the same before and after.

**Do pictures arrive?** The driver's "Success" lines prove nothing. In `run.txt`, "camera receivers with pictures" lists the interrupts of `csid`/`ife` that grew between 30 s and 60 s. Each camera has its own receiver (a colour camera can take two), so four tracking cameras need at least four lines. A camera without pictures is named in `sensors.log`: `Camera <number> streaming stalled: no first frame received`. Cameras 0-3 are for tracking (front left, front right, side left, side right), 4 and 5 in colour.

**What could change a chip's firmware, and what stops it.** The preload library is `image/src/island/shim.c`, built with `-DQ3S`. A message about an update kills everything at once.

| Way | Stopped by |
| --- | --- |
| `swd/update_firmware` and the other files of that folder (only `hotplugd` uses them) | kernel patch; `/dev/null` over the files; `/sys` read-only; `hotplugd` and the images not packed |
| `hotplugd`, `fw_init`, `board_init`, `flashswap.sh`, charger and maintenance updaters | not packed, not in the HAL lists; the test refuses to start when one is on the disk |
| `updateFirmware` for controllers (the sensors service calls `syncboss_input_update_firmware`) | preload library: function refused, packets refused; images not there |
| `syncboss_update_firmware`, `reset_to_spl`, `fwupdate_unlock`, the three forced controller updates, FPGA flash, display bridge | the same |
| Packets written to `/dev/syncboss0` directly: unlock, prepare, write, restart into the updater, controller registers 0x21 and 0x23, FPGA writes, debug shell, provisioning, pairing keys | preload library (`mcu_change()`) and the kernel, for every program |
| `vendor.syncbosshal.fw_update_complete`, `persist.vendor.syncbosshal.disable_fw_version_check` | set to "nothing to update" and "check"; with a wrong version in the headset the service stops, it does not update |
| `/dev/ttyACM0` (second way to a SyncBoss), backlight chip (`bootload`) | not among the sandbox's device files; `/sys` read-only |

The cameras' 2.9 V comes through a switch that belongs to the TrustZone app `sensorlock`, like the microphones' power. For the cameras it is on without that app.

## Drivers left out on purpose

| Driver | Why |
| --- | --- |
| `qcom_spss`, `spcom`, `spss_utils` | Secure processor: it holds keys |
| `pdfu_initiator` | Updates the charger's firmware |
| `sensorlock` | See Microphones |
| `ufs_qcom` (SteamOS mode only) | Without it nothing can write to the headset's storage |
| `sched-walt`, `llcc_perfmon` | Quest OS does not load them either |
| `usb_f_ccid/cdev/diag/gsi/qdss`, `dcc_v2`, `core_hang_detect`, `qcom_soc_wdt`, `gh_virt_wdt` | Debugging and watchdogs, not looked at |

## Changes to the kernel

| Change | Why | Tested |
| --- | --- | --- |
| `config/quest3s.fragment` | What systemd and SteamOS need; no LTO; network block device; game controllers | Boots; the disk from the PC works, game controllers not tried |
| `q3s-dmabuf-sync-file.patch` | Linux 6.0's sync-file calls, which gamescope and Vulkan windows use | Yes |
| `q3s-no-mcu-flashing.patch` | Refuses firmware updates of the SyncBoss, the camera FPGA and the controllers, over the debug wires (SWD) and as packets through `/dev/syncboss0` | Yes: in the running kernel 40 of 40 forbidden packets got "not permitted" (sent too long on purpose, so that the driver would have thrown them away without the block). Same answers as the preload library on 20 million random packets |
| `q3s-bluetooth-qca6490.patch` | Bluetooth setup in the newer chips' format | Yes |
| `q3s-ncm-lost-timer.patch` | The USB network lost its last packets under load, and SteamOS's disk hung | No, `qmult` 50 avoids it until then |

## Things that went wrong, and the fix

- **Sound card missing, "apm is not up".** The ADSP's audio part starts only when two of Meta's programs run first: `pd-mapper` and `audioadsprpcd audiopd`. `pd-mapper` drops its rights, so `/dev/urandom` has to be readable for everybody.
- **The DSP refuses the audio graph (error 1), then crashes on it.** Meta's plug-ins `xra_render_capi.so` and `xra_capture_capi.so` come from `/vendor/lib/rfsa/adsp`, not from `/vendor/dsp`, and need the `xra_resources` folder next to them. Without that folder the ADSP crashes; it restarts by itself in 0.15 s.
- **Sound card waits for ever.** The kernel holds it back until `sensorlock` has a driver. Giving that device any driver (`driver_override`) lets the speakers start; the microphones stay without power.
- **`/dev/syncboss0`: ENODEV, then EINVAL.** Load `meta_swd` first, then set `transaction_length`.
- **Screen scrambled.** One plane cannot feed 1920 pixels of width: two planes, left and right half.
- **Windows keeps the driver for the console alone** when the network link is added. The link has its own USB product number.
- **SteamOS's disk hung after 20 to 170 s.** The kernel's USB network sends its last, partly filled packet from a timer. With all buffers in use nobody starts that timer again. 100 buffers (`qmult` 50) avoid it, `q3s-ncm-lost-timer.patch` repairs it.
- **SteamOS's disk was read-only.** Its btrfs has a "block group tree", which 5.10 can only read. SteamOS's own `btrfstune` converts it once (in the changes file, not in the image).
- **Every firmware failed (-110), so no GPU and no ADSP.** `firmware_class/parameters/path` keeps the line end of `echo`; use `printf`.
- **The display program took the wrong screen.** The first connector is a virtual one; it now looks for the one with 1920x3664.
- **Steam closed after a minute.** The port's `q3scomposer` restarts it five times to find the best drawing mode, but Steam still waited 60 s for SteamVR each time. The start image skipped the wait (`q3s_vrauto=0`) until SteamVR started by itself.
- **The delete key of the VR keyboard could not be reached.** gamescope makes a program's windows as big as the screen, except when the program is called exactly `steamwebhelper`. The port had renamed it to `steamwebhelper.q2real` to put its own script in front, so the keyboard's window was 1920x1080 instead of 1281x419, and the beam ended up too far left. On the 3S the program keeps its name and Valve's `steamwebhelper.sh` starts the port's script (`TEXTS` in `pack_ramtest.py`). Measured with a made-up hand (2026-12-29): before, the beam stopped before the delete key; now all 59 keys are hit, and one pull of the trigger on delete sends one delete. The Quest 2 image has the same code, so probably the same problem; not touched.
- **Sleep mode ended with no button.** `q2sleep` listened to the Quest 2's button names. On the 3S they are `pmic_pwrkey`, `pmic_resin` and `gpio-keys`.
- **An old SteamVR driver and graphics layer.** The image took the port's programs from an old release and only renewed some of them, while the tracker's reader was new. `CURRENT` in `pack_ramtest.py` takes them from the repository, and `tools/test_quest3s.py` compares the finished image. With them came the settings page and the Quest-style menu.
- **Steam switched Bluetooth off and on every 20 s.** On its sign-in page it wants to be found by a phone, and advertising failed: SteamOS asks for "LL privacy", and with that Linux 5.10 allows no advertising. `steamos-root.sh` turns that setting off.
- **Steam's web helper crashes when SteamVR starts, sometimes.** It is the desktop's Steam, which ends itself at that moment to come back in VR. It still tries to open its VR pages, with a kind of semaphore this GPU driver does not have. The new Steam is there 7 s later; nothing is lost.
- **Sound only came through at 4 KB/s.** A stream that ran dry never plays again. `q3stone` fills gaps with silence and closes the stream after 3 s.
- **Straight lines looked bent inwards.** The port's desktop view used the lens curve the wrong way round, so it added to the lens's own bending. Meta's formula was read from `libvrapiimpl.so` in the headset's firmware (`Distortion_HmdConfig.cpp`, headset type 0x111 = 3S).
