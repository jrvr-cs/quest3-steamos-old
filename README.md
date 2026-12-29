# SteamOS on the Meta Quest 3, started from RAM

An experimental port of Valve's Steam Frame SteamOS to the Quest 3 (`eureka`). The kernel and startup system are loaded with `fastboot boot`, and SteamOS's disk stays on the PC and reaches the headset over the USB cable. Nothing is flashed.

> **Status, 2026-12-29: SteamOS and Steam start on a Quest 3.** Steam's sign-in screen runs at about 60 pictures a second in the PC window, drawn by the headset's GPU. Nothing readable has appeared in the lenses yet. The first try showed stripes (CPU drawing in the 3S layout), the second a black screen (the display driver refused every frame that did not name the connector). Both causes are changed; the last change is tested against a copy of the driver's rule, not on a headset.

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
| `2-get-firmware.bat` | Copies the GPU, Wi-Fi and Bluetooth firmware from your own headset (Quest OS has to be running) |
| `3-boot-test.bat` | Starts a small test system from RAM. Saves a report in `logs` and shows an alignment screen: set the picture with the volume and power buttons. SteamOS uses those values too |
| `4-get-steamos.bat` | Downloads SteamOS 0.5.12 from Valve's servers and checks it against Valve's checksum |
| `5-boot-steamos.bat` | Starts SteamOS from RAM. Keep the window open: the disk is on the PC |
| `6-window.bat` | Shows SteamOS's desktop in a window on the PC, with mouse and keyboard. Use it to join Wi-Fi |

Do step 3 before step 4: if the test system does not work, SteamOS will not either.

The LED in the test: blue means the kernel started, green means USB is up, red means no USB controller was found.

## What to expect

| Part | State |
| --- | --- |
| Kernel 5.10.252 and 272 drivers | Built from Meta's Quest 3 source. Starts; 127 drivers load in the test |
| Display | Ported to the Quest 3's two 2064x2208 panels. Confirmed in the test: both eyes see one level picture with shift 144 and tilt 21.0 (the panels are mounted at an angle). SteamOS's desktop uses the same correction, not seen yet |
| Lens correction | An estimate, not Meta's numbers. Adjustable, see below |
| GPU | Works for Steam: Vulkan on Turnip (Adreno 740v3). The lens correction now uses it too, not tested yet |
| SteamOS desktop and Steam | Start. Steam's sign-in screen appears; nobody has signed in yet |
| Wi-Fi, Bluetooth | Wi-Fi starts and finds networks; not joined one yet. Bluetooth not tested |
| Sound, cameras | Left out for now |
| SteamVR, head and controller tracking | Not ported. SteamVR is switched off |

SteamOS restarts the headset into Quest OS after 60 minutes, when the cable is unplugged, or when the PC stops answering.

### Lens correction

Create `/var/lib/q3s/quest3-lens` in SteamOS with any of these lines, then run `q3sdisplay gpu`:

```
focal=0.0299
k1=0.45
k2=0.5
up=0.0
inward=0.003
tilt=21
flip=1
```

`inward` is how far each picture sits toward the nose, in metres; `tilt` is the panels' mounting angle. Without these two, the values saved by step 3 are used. `flip=0` turns the picture by 180 degrees, if it is upside down.

## Building

The `build` workflow compiles the kernel and packs `parts`. It has not been run yet. The first `parts` were built by hand from the same sources with clang 18.

| Folder | Contents |
| --- | --- |
| `kernel/` | Kernel options SteamOS needs, added to Meta's Quest 3 configuration |
| `patches/` | Quest 3 changes to the Quest 2 and 3S port, and a build fix for newer compilers |
| `port/` | Packs the parts, and the tests |
| `src/` | Sends the test report to the PC |
| `tools/` | The scripts behind the `.bat` files |

## Credits

- [Pubert-CS/quest2-steamos](https://github.com/Pubert-CS/quest2-steamos), based on [URFAVF3MBOY's original port](https://github.com/URFAVF3MBOY/quest2-steamos) (MIT). This project is a set of changes on top of its Quest 3S support. `tools/q3s_serve.py`, `tools/q3s_remote.py` and `tools/steamos_fetch.py` come from there.
- [nicolas-riera/Quest1-SteamOS](https://github.com/nicolas-riera/Quest1-SteamOS) (MIT), for the idea of keeping everything in RAM
- [Meta's kernel source](https://github.com/facebookincubator/oculus-linux-kernel) (GPL-2.0). `patches/kernel-newer-clang.patch` is GPL-2.0 too.

SteamOS and Steam belong to Valve, the firmware to Meta and Qualcomm. None of it is in this repository. Do not share your `firmware`, `steamos` or `parts` folders, or the `.img` files made from them.
