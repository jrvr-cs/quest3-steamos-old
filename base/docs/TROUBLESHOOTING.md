# Troubleshooting

## Getting the logs off the headset

1. **Hold both volume buttons for 2 seconds.** With a keyboard plugged in, **Ctrl+Alt+U** works too. From a terminal, run `q2usbpc`; that also works without root.
2. The headset collects its logs and switches its USB-C port to device mode. **Unplug the hub or keyboard and connect the PC cable.**
3. The PC sees a small USB drive called **`Q2LOGS`**. If someone asked you for logs, send them the one file **`0-SEND-THIS.zip`**. It has everything except crash dumps and files that don't fit into 9 MB. It can contain your Steam account and Wi-Fi names, so don't post it in public.
4. Unplug the PC cable, or wait 3 minutes. The port goes back to host mode by itself.

In device mode, the PC also sees a **serial port** with a root shell. Use PuTTY or any terminal program at 115200 baud.

Without a cable: with SSH set up (`/var/lib/q2/authorized_keys`, see [SETTINGS.md](SETTINGS.md)), `ssh root@<headset IP>` works over Wi-Fi, and the logs are in `/var/log/q2`.

Files bigger than 2 MB are left off the drive and listed in `skipped-files.txt`.

## What's in the logs

| File                                           | What it's for                                                                                     |
| ---------------------------------------------- | ------------------------------------------------------------------------------------------------- |
| `kmsg-current.log`, `kmsg-prev1.log`       | Kernel log of this boot and of the last one. Start here for boot problems, crashes and GPU faults |
| `q2steam.out.txt`, `q2steam-exits.log.txt` | Steam's and gamescope's output; when and why Steam restarted                                      |
| `steam-*.txt`                                | Steam's own logs (console, web interface, game processes, compatibility tools)                    |
| `vr-*.txt`, `vrlive-*.txt`                 | SteamVR's logs, including frame timing                                                            |
| `proton-log.txt`, `proton-fix.txt`         | The last game's shortened Proton log; what the Proton fixes did                                   |
| `kwin-nested.txt`                            | The "+" desktop                                                                                   |
| `audio.txt`                                  | Sound setup                                                                                       |
| `buttons.txt`                                | Power and volume button presses                                                                   |
| `steam-frameid.txt`                          | What Steam's namespace replaced (Frame identity, blocked firmware updaters)                       |
| `journal-warnings.txt`                       | Warnings and errors from the system journal                                                       |
| `metapose.txt`, `island-test.txt`          | Meta tracker status. `metapose.txt`, `ctlinput.txt` and `kmsd.txt` are in memory; `metapose-copy.txt` etc. are the copies on the storage, for after a crash |
| `state-now.txt`                              | Running processes and memory when the logs were collected                                         |

## Common problems

**The SteamVR menu does not open.** Press both volume buttons together briefly; Steam needs a minute or two after boot. If nothing appears, collect the logs: `vr-vrdash.txt` / `vrlive-vrdash.txt` says `dashboard does NOT open` and why, `buttons.txt` shows whether the press arrived.

**Discover is empty, or "Install Chromium" fails.** Fixed since desk-455. On an older image: `sudo flatpak remote-add --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo`, then `sudo flatpak install flathub org.chromium.Chromium`.

**The controllers don't vibrate.** `/run/q2haptics.txt` says whether Meta's service took it. It starts with the tracking, and needs the controllers paired.

**Black screen, or neither logo nor boot log shows.** You may have flashed the wrong image. Go back to the boot menu (Volume Down + Power) and flash `boot_steamos.img` again. If SteamOS was never copied to internal storage, use the USB image ([INSTALL.md](INSTALL.md)).

**The boot log stops at "waiting for the SteamOS drive".** The boot image is looking for SteamOS on a USB drive. That's either because it's the USB image, or because the internal copy is missing. Plug the USB drive in, or flash the normal image.

**Something breaks during boot.** If the boot script hits a problem before systemd starts, it switches the USB port to device mode and opens a serial shell. Connect the PC and open the serial port to read the error.

**Steam doesn't come up in VR.** Wait two minutes; the first start after boot is slow. Then get the logs and look at `q2steam-exits.log.txt`. If gamescope keeps crashing, the launcher falls back to headless mode for that boot.

**A game closes right away.** Turn on the log (`sudo touch /var/lib/q2/gamelog`), start the game again and look at `proton-log.txt`. If the game is RPG Maker or another Ruby-based game, check `proton-fix.txt` to see whether the Ruby fix was applied. If the game says it can't open sound ("OpenAL", "DirectSound", "XAudio"), that's the missing sound support. Try again a few minutes after boot.

**Steam's interface stutters.** Known; it is worst while Steam loads a lot at once. The VR picture itself should keep 90 frames per second; `vr-*.txt` shows the compositor's frame timing.

**Stutter when looking around, or a 2D game runs badly.** The compositor gets 13.9 ms of GPU time per frame at 72 Hz (the default) and 11.1 ms at 90 Hz. The theater screen of a 2D game needs about 12 ms, so it drops frames at 90 Hz. In `vrserver-stdout.txt`, the line `tick -> on the panel` shows when frames reached the panel: one value means steady timing; a second, ~11 ms later value means frames missed their refresh.

**Garbage on the panel (washed out, streaks, vertical bands).** That came from the old 72 Hz mode that changed the frame length by hand. 72 Hz now uses Meta's panel mode; if garbage shows up, set `/var/lib/q2/vrhz` to `90` and send the logs.

**Blurry picture with colour fringes, or glitchy head tracking.** Check that `/var/lib/q2/vrfacet` doesn't contain `1`. SteamVR's Facet renderer causes exactly that on the Quest 2.

**The two eyes don't line up, or one eye alone looks better.** The slider between the lenses has three positions; push it until it clicks into one. SteamVR reads it only when it starts, so restart SteamVR after moving it (`q2vr stop`, then `q2vr start`).

**Black blocks in the right eye.** Prevented by `flushall` in `/var/lib/q2/compositor_tu` (the default is `nobin,hiprio,flushall`). If they show up with that setting, send the logs.

**An Android app hangs at "Waiting for boot".** Check that `/var/lib/q2/lepton-cmdline` exists and contains `androidboot.mode=normal`. Without it, a headset powered on with USB plugged in boots the container in charger mode.

**An Android app crashes as it starts its VR session.** Check `/var/log/q2/vrlogs/lepton-steamlaunch-<app id>.log` for a crash in `vulkan.freedreno.so` called from `ImportVulkanSemaphore`: that means the Android GPU driver without the shared-semaphore fix is installed (the image predates it).

**Steam crashed, and SteamVR quit with "stalled cross-thread pipe".** SteamVR exits when Steam goes away under it. Start VR again with `q2vr start` after Steam is back.

**Volume buttons do nothing.** Check `buttons.txt`, and that `/var/lib/q2/nobuttons` doesn't exist.

## Going back to Quest OS

Flash your stock boot image ([INSTALL.md](INSTALL.md#going-back-to-quest-os)). Nothing outside `boot` and `userdata` was ever changed.
