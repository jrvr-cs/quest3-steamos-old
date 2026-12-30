# The SteamOS port this project is built on

These files come from [Pubert-CS/quest2-steamos](https://github.com/Pubert-CS/quest2-steamos), branch `3S`, commit `f537f214f682c2d6f9e4a617cf422fa76e5a6054`, which is based on [URFAVF3MBOY's original port](https://github.com/URFAVF3MBOY/quest2-steamos). Both are under the MIT licence in [LICENSE](LICENSE).

They are a copy, so this project builds without that repository. Only what the Quest 3 needs is here, and the Quest 3's changes are already in the files. File names and texts still say Quest 2 or 3S in many places; the packing scripts rename them.

| Folder | Contents |
| --- | --- |
| `quest3s/` | Start-up, hardware, sound, tracking and PC window for the headset |
| `image/src/` | The port itself: its start script `init`, SteamVR driver (`hmd`), display layer (`layer`), tracking guard (`island`) |
| `image/prebuilt/` | Compiled parts: Mesa's Adreno driver and small helpers |
| `start/` | The small Alpine Linux that starts SteamOS, and the port's compiled tools |
| `gpu-driver/`, `patches/turnip-*` | How Mesa's driver was built |
| `patches/q3s-*`, `kernel/ntsync` | Changes to Meta's kernel, and the driver for the threads of Windows games |
| `docs/` | The original documentation. Settings and commands with `q2` in their name have `q3s` on the headset |

`start/` was taken out of the original's `boot_steamos_usb.img`. Its Quest 2 kernel, drivers, sound files and firmware were left out.

Compiled programs of others in here, with their sources: [Mesa](https://gitlab.freedesktop.org/mesa/mesa) (MIT), [Alpine Linux](https://gitlab.alpinelinux.org/alpine/aports) with BusyBox and others (each package its own licence), [fuse-overlayfs](https://github.com/containers/fuse-overlayfs) (GPL-2.0-or-later), [cabextract](https://www.cabextract.org.uk) (GPL-3.0-or-later).
