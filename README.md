# SteamOS on the Meta Quest 3, started from RAM

An experimental port of Valve's Steam Frame SteamOS to the Quest 3 (`eureka`). The kernel and startup system are loaded with `fastboot boot`, and SteamOS's disk stays on the PC and reaches the headset over the USB cable. Nothing is flashed.

> **Status:** SteamOS displays the desktop on the Quest 3 and in the PC window. Wi-Fi connects, the head tracker receives roughly 800 IMU samples per second, and head rotation and sound are confirmed on a headset. SteamVR runs at 90 pictures a second. Position tracking of the head and both controllers works with Meta's own tracker and is confirmed on a headset. New and not tried on a headset yet: SteamVR starting by itself, the boundary, the headphone socket, louder speakers and the colour cameras.

## What it does to the headset

- The scripts can only run three fastboot commands: `devices`, `getvar` and `boot`. Flashing and erasing are refused in the code.
- They refuse any headset that is not a Quest 3 with an unlocked bootloader.
- The driver for the headset's internal storage is left out of both images, so SteamOS has no way to write to it.
- Hold **Power for 10 seconds** to go back to Quest OS at any time.

One exception the scripts cannot control: the Quest 3S port's notes say that headset's bootloader clears the active slot's "unbootable" flag when it runs `fastboot boot`. The Quest 3's may do the same.

## You need

- A Quest 3 with an unlocked bootloader and USB debugging on
- Windows with Python 3.12, 7-Zip and Android platform-tools (found in PATH, `Downloads` or the usual folders)
- A USB data cable, and about 25 GB of free space for SteamOS
- The `parts` folder. It is not in the repository; the `build` workflow makes it.

## Steps

| Run | What happens |
| --- | --- |
| `1-probe.bat` | Reads the firmware version, panel and drivers. Changes nothing |
| `2-get-firmware.bat` | Copies the GPU, Wi-Fi and Bluetooth firmware, and the files for charging, sound and position tracking, from your own headset (Quest OS has to be running) |
| `3-boot-test.bat` | Starts a small test system from RAM. Saves a report in `logs` and shows an alignment screen: set the picture with the volume and power buttons. SteamOS uses those values too |
| `4-get-steamos.bat` | Downloads SteamOS 0.5.12 from Valve's servers and checks it against Valve's checksum |
| `5-boot-steamos.bat` | Starts SteamOS from RAM and goes straight into SteamVR. The screens stay dark for about 20 seconds, then Steam's start video plays; its last picture stays until SteamVR is there. Keep the window open: the disk is on the PC. For developers: `--log` shows the text log in the headset instead of the loading picture, `--desktop` stays on the desktop. `--basic` leaves out charging, sound, head tracking and position tracking |
| `6-window.bat` | Shows SteamOS's desktop in a window on the PC, with mouse and keyboard. Use it to join Wi-Fi. The buttons below the picture start and stop SteamVR and the cameras, centre the view, draw the boundary and run the tests |
| `7-log.bat` | Shows the headset's log live on the PC: everything, or only SteamVR, games, tracking, the start or errors, or lines with a word of yours (`7-log.bat errors`). The full logs are in `logs` |

Do step 3 before step 4: if the test system does not work, SteamOS will not either.

The LED in the test: blue means the kernel started, green means USB is up, red means no USB controller was found.

## What to expect

| Part | State |
| --- | --- |
| Kernel 5.10.252 and 272 drivers | Built from Meta's Quest 3 source. Starts; 127 drivers load in the test |
| Display | Ported to the Quest 3's two 2064x2208 panels. Confirmed in the test: both eyes see one level picture with shift 144 and tilt 21.0 (the panels are mounted at an angle). SteamOS's desktop uses the same correction and shows in the lenses |
| Lens correction | Meta's own numbers for the Quest 3, from its `xrs-hmdconfig` file. They reproduce its stated field of view (54 degrees outward, 40 inward) with the panels' tilt of 21 degrees. The desktop and SteamVR use the same |
| GPU | Works for Steam: Vulkan on Turnip (Adreno 740v3). The lens correction uses it too, about 6.5 ms a frame |
| SteamOS desktop and Steam | Start. Signing in with the QR code on the desktop and the Steam app on a phone works |
| Wi-Fi, Bluetooth | Wi-Fi connects and reaches the internet. Bluetooth is off until **Bluetooth on / off** in the PC window switches it on, see below |
| Charging | Works, but a PC port often gives less than SteamOS uses (about 9 W), and then the battery drains while plugged in. SteamOS shows "discharging" for that reason. A USB 2 port or cable is limited to 500 mA, USB 3 to 900 mA; a USB-C port with a C-to-C cable can give more. The window of `5-boot-steamos.bat` shows the battery once a minute |
| Speakers | PipeWire uses the Quest 3 speakers by default. A fresh RAM boot registered the audio DSP service and accepted every buffer in a speaker playback test. The speakers' temperature cannot be read here, so a limiter (`src/android/loud.h`) keeps peaks at 25% and the average over about 2 seconds at 10% of full level, and lifts quiet sounds |
| Headphone socket | Written, not tried yet: sound moves to it when something is plugged in, at half of full level |
| Microphones | Not possible for now. Their power switch belongs to a program in the chip's protected area that only starts under Quest OS |
| Head rotation | Works on the desktop and feeds SteamVR. Calibrate it once, see below. No position: leaning does nothing |
| SteamVR | Runs on the headset at 90 Hz. Starts by itself, with position tracking once its test has passed, otherwise with head rotation only. The distance between the eyes follows the lens wheel when SteamVR starts. The lens correction is the desktop's (compared: at most 0.0002 apart in tangent) |
| Controllers | Buttons work, and both are tracked |
| Position tracking, tracking cameras | Works: about 800 head positions a second, 2 ms old, all four tracking cameras deliver. Meta's position is the point between the eyes, unlike on some Quest 2 versions, so nothing is added to it. It starts together with SteamOS and starts again by itself, up to three times, if it stops |
| Boundary | Written, not tried yet: 2 x 2 m around you, or the edge that you draw. It does not know walls or furniture |
| Late aiming | Works: the world stays still in quick head turns. Checked in the finished pictures: 74 test dots were on average 0.05 degrees from their true direction, at most 0.3. Every finished SteamVR picture is turned to the newest head position just before it is shown, and a missed picture is replaced by the last one, turned. In a simulation of quick head turns the average (RMS) error fell from about 2 degrees to 0.2 |
| Colour cameras | Work: a view of the room in SteamVR, upright, in the right size and with the right colours. The headset restarted 35 seconds after they were first switched on. With Bluetooth off, a lighter program and nothing else opening the camera devices it has not happened again so far. About 30 pictures a second, so moving things are less smooth than under Quest OS |
| Depth sensor | Not ported |

SteamOS restarts the headset into Quest OS after 24 hours, when the cable is unplugged, or when the PC stops answering.

### Head tracking

Press Ctrl+Alt+K once in the PC window and follow the text in the headset: look straight ahead, down, and ahead again. This measures how the motion sensor sits in the headset and is kept in `/var/lib/q3s/imu-mount`. After that the desktop stays in place when you turn your head. Ctrl+Alt+C puts it in front of you again.

The kernel refuses every firmware update of the motion chip, the cameras' FPGA and the controllers (`q3s-no-mcu-flashing.patch` of the 3S port).

### SteamVR

It starts by itself with `5-boot-steamos.bat`. **SteamVR on / off** in the PC window stops it and starts it again. Without position tracking, calibrate the head rotation first. While SteamVR runs, that window's mouse aims a controller in VR: left button is the trigger, right button B, wheel the thumbstick, Esc the menu. Press the button again to stop. If the picture stays black, press it again too; the desktop comes back.

`/var/lib/q3s/panelscale` is the size of SteamVR's picture in percent (80), `/var/lib/q3s/vrwidth` the width rendered per eye (1760).

### Position tracking

`2-get-firmware.bat` copies Meta's tracking program, its libraries and this headset's calibration to `extras/tracking.tar`. **Test position tracking** in the PC window then sends them to SteamOS, loads the camera drivers and runs the program for 75 seconds. The result appears in the window of `5-boot-steamos.bat`, and a report is saved in `logs`. If the test finds a head position, SteamVR uses it from then on; delete `/var/lib/q3s/metatracking` to go back to rotation only.

Firmware updates are blocked three times during this: the kernel refuses the commands, a guard library in Meta's programs refuses them too, and no firmware image for the motion chip, the cameras' FPGA or the controllers is copied. Any sign of an update in the logs stops everything.

### Tune the tracking

What you see has to be drawn for the place where your head will be when the picture lights up, about 37 ms later. **Tune the tracking** in the PC window corrects what is left: look at something near you in SteamVR, shake your head, and move the right thumbstick up or down until the thing stands still. Press A to keep it. The value is in `/var/lib/q3s/lookahead`, in milliseconds, and counts for the controllers too.

### Late aiming

SteamVR has to guess where your head will be when a picture lights up, and that guess is wrong whenever a movement starts or stops. The layer measures how long that takes (37 ms), and the driver guesses place and direction for that moment. Then the layer turns every finished picture once more, using the newest head position and the time at which this picture will really light up. It corrects turning only, not leaning. **Late aiming on / off** in the PC window switches it and restarts SteamVR, to compare; `/var/lib/q3s/tw` with `0` in it means off. The window of `5-boot-steamos.bat` shows its numbers every 20 seconds (`q3s-room: pictures in 10 s`, and `guesses in 10 s` for how far the head was from where it was expected).

### Check the picture

**Check the picture** in the PC window runs for a minute and a half while SteamVR and position tracking run. There is nothing to do but keep the headset on. It shows coloured dots, saves the finished pictures as they go to the panels together with the head's position, and measures what slows the room view down. The report goes to `logs` on the PC. The room itself is never in it, but whatever SteamVR shows is.

### Screens going dark

If both screens went dark about half a minute after the start: the display driver sometimes started before the supply of the panels was there and went on without it, and the kernel then switched that supply off as unused. The display driver now waits for it. The log says `the panels' supply: enabled, used by 1`.

### Games

**Send a game report** in the PC window saves what Steam, SteamVR, Proton and the game said last, the programs that crashed and how much memory was left, in the newest folder in `logs` on the PC. Press it within a few minutes after a game did not start. For Proton's own log, which costs speed: `touch /var/lib/q3s/gamelog` and start SteamOS again.

**Start video:** the headset plays the start video that belongs to Steam, from your own SteamOS disk (`port/q3movie`); none is in this repository. It prefers the Steam Frame's (`steamui/movies/steamframe_startup_450x450.webm`), then the general ones, and a video of your own goes first: put it as `deck_startup.webm` into Steam's `config/uioverrides/movies` folder on SteamOS, like on a Steam Deck. The log lists every start video it finds. The first start with a new video takes longer: the headset prepares the video for the next ones in the background (`/var/lib/q3s/startmovie.cache`). A disk without a start video shows a loading picture instead. Off: `touch /var/lib/q3s/nostartmovie`.

**Tracking during the start:** Meta's tracking files are 380 MB, and reading them over the cable took 21 seconds. The headset notes which parts the programs use (`port/q3hold`, after a minute of tracking) and reads only those at the next start, early on (`port/q3ahead`), so tracking gets ready while the video plays. Playing the video while everything else loads, and keeping its last picture, follows [Quest1-SteamOS](https://github.com/nicolas-riera/Quest1-SteamOS).

While a VR game runs, the window of `5-boot-steamos.bat` shows its pictures per second. What helps games on the Quest 3: the threads of Windows games wait for each other in the kernel (`ntsync`) instead of in a separate program; while a game runs, Steam's and SteamVR's web pages keep to two of the six cores and their memory is compressed; and the kernel needs less time for finding free memory. The first run with these: not measured yet.

If a game shows coloured blocks or lines, **Game colours wrong?** switches how its pictures are handed to SteamVR: as the graphics driver does it (normal), or plain. Start the game again after it.

Windows games made for a PC need more memory than the headset's 8 GB leave: in Gorilla Tag 5 GB lay compressed and the picture rate fell from 44 to 11. While a game runs, what it has not used for about a minute now goes to a file of 4 GB on SteamOS's disk on the PC (`port/q3memory`, not confirmed on a headset yet). **Memory on the PC on / off** switches that from the next start on. When SteamVR's menu opens, Steam's pages get all cores and go before the game. Every minute the log says what the memory is used for. With a USB 3 cable and port, everything SteamOS loads comes faster; the log's `USB` line says which speed the connection has and which one the headset can do.

During large downloads position tracking could stop for one to two minutes, because Meta's sensor program waited for the disk. Its log files now lie in memory, its program files stay in memory, and the threads that read the sensors go first. Not confirmed yet.

### Bluetooth

**Bluetooth on / off** in the PC window switches it, and SteamOS keeps the choice. It needs the kernel with `patches/quest3-bluetooth.patch`: with an older one it stays off, because a chip that stopped answering made that kernel crash and the headset restart. Now only the chip is started again, up to 5 times, and the log says why.

The Steam app on the phone finds the headset through a Bluetooth advertisement while Steam shows its sign-in page. The kernel log says `advertising` when the chip has taken it, or `advertisement refused` with the reason. Not tried yet.

To get a kernel that GitHub built: open the newest successful run under Actions, download `parts` at the bottom of its page, and put the files in it into the folder `parts`, over the old ones.

### Size of SteamOS's disk

SteamOS sees a disk of up to 200 GB, depending on the free space of the PC (20 GB stay free). It lies in `steamos/disk.img`, `disk.img.changes` and `disk.img.more`, which belong together: delete all three or none. `disk.img.more` shows its full size, but takes only as much space as SteamOS uses.

### Power button

A short press opens or closes the SteamVR menu and does nothing while SteamVR is starting. It does not put the headset to sleep, because the button is easily touched while putting the headset on. Hold it for 2 seconds for the power menu, for 8 seconds to force the headset off. Sleep from Steam's menu still works and keeps the displays powered but dark. `/var/lib/q3s/tapsleep` makes a short press sleep again.

### After a sudden restart

Let the headset start Quest OS and run `5-boot-steamos.bat` again without restarting it in between. Before it goes to the bootloader, the program copies the reason for the last restart, and the last kernel messages if the headset kept them, to `logs` (`last-restart`).

### Level the view

On the headset this was tested on, +1.0 degrees made a slight tilt go away. If the world tilts a little when you turn your head: press **Level the view** in the PC window while SteamVR runs, look straight ahead, turn your head left and right, and move the right thumbstick up or down until it stays level. A keeps it, B goes back to 0. The value is in `/var/lib/q3s/view_pitch`, in degrees. The window of `5-boot-steamos.bat` also shows how far the tracker's idea of upright is from the motion sensor's (`q3s-level`).

### Boundary

SteamVR shows walls when you come near the edge of a 2 x 2 m square around the place where you were when it started. The square knows nothing about your room. To set the real edge, hold both thumbsticks in for 3 seconds while SteamVR runs, or press **Draw the boundary** in the PC window. The steps show in the headset:

1. Put the right controller on the floor and squeeze its side button. It vibrates.
2. Hold the side button, walk along the edge of the free space, and let go. It vibrates longer when the boundary is set.

It has to be drawn again after every start of SteamOS, and after position tracking had to start again. The number in `/var/lib/q3s/area` is the size of the square in metres; 0 switches it off.

### Colour cameras

While SteamVR runs, press both thumbsticks in together, or **Cameras on / off** in the PC window, to see the room; the same again goes back. The pictures are straightened with this headset's own lens calibration and are right at a distance of 1.5 m; nearer things look slightly off.

**Test the cameras** saves a report with one picture of your room in `logs` on the PC.

### Lens correction

Create `/var/lib/q3s/quest3-lens` in SteamOS with any of these lines, then run `q3sdisplay gpu`:

```
focal=0.0301937
up=0.0
inward=0.003
tilt=21
flip=1
predict=0.02
track=1
```

`inward` is how far each picture sits toward the nose, in metres; `tilt` is the panels' mounting angle. Without these two, the values saved by step 3 are used. `predict` is how many seconds ahead the head's movement is guessed, `track=0` switches head tracking off. `flip=0` turns the picture by 180 degrees, if it is upside down.

## Building

The `build` workflow compiles the kernel, the SteamVR driver and the headset programs, and packs `parts`.

| Folder | Contents |
| --- | --- |
| `base/` | The Quest 2 and 3S port this is built on, with the Quest 3's changes. See [base/README.md](base/README.md) |
| `kernel/` | Kernel options SteamOS needs, added to Meta's Quest 3 configuration |
| `patches/` | Changes to Meta's kernel: sound, Bluetooth, and a build fix for newer compilers |
| `port/` | Packs the parts, and the tests |
| `src/` | Programs for the headset, and the build script for the SteamVR driver, its display layer and the tracking guard |
| `third_party/` | The Vulkan headers the display layer needs (Khronos, Apache-2.0 or MIT) |
| `tools/` | The scripts behind the `.bat` files |

A build fetches two things that are too large for a repository: Meta's kernel source from GitHub and the compiler it is made for from Google. Everything else is here.

## Credits

- [Pubert-CS/quest2-steamos](https://github.com/Pubert-CS/quest2-steamos), based on [URFAVF3MBOY's original port](https://github.com/URFAVF3MBOY/quest2-steamos) (MIT). This project started as changes to its Quest 3S support, and `base/` is a copy of the parts it needs. `tools/q3s_serve.py`, `tools/q3s_remote.py` and `tools/steamos_fetch.py` come from there.
- [reframed-vr’s Quest 3 tracking notes](https://github.com/Producdevity/reframed-vr/blob/master/docs/quest3-tracking-protocol.md), for the Eureka IMU sample format and fallback gain values
- [nicolas-riera/Quest1-SteamOS](https://github.com/nicolas-riera/Quest1-SteamOS) (MIT), for the idea of keeping everything in RAM
- [Meta's kernel source](https://github.com/facebookincubator/oculus-linux-kernel) (GPL-2.0). `patches/kernel-newer-clang.patch` is GPL-2.0 too.

SteamOS and Steam belong to Valve, the firmware to Meta and Qualcomm. None of it is in this repository. Do not share your `firmware`, `steamos` or `parts` folders, or the `.img` files made from them.
