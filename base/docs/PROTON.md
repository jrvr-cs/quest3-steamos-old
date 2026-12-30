# Windows games (Proton)

Windows games run through Valve's ARM64 build of Proton, the same one the Steam Frame uses. The game's x86-64 code runs through FEX, inside Proton (ARM64EC). Install and start games from Steam as usual. Flat games show up as a window in VR.

Tested: **OneShot** (AppID 420530) runs.

## Known limits

- **Sound right after boot.** A game started before the audio system is ready can fail to open its sound device. OneShot showed "Error creating OpenAL context" then; it worked once the system had been up for a few minutes.
- **The first start of a game is slow.** Proton sets up a new prefix, and FEX translates the game's code for the first time.
- **Proton logging is off** (since desk-446), it costs a little speed. To find out why a game fails, turn it on first: `sudo touch /var/lib/q2/gamelog`, then start the game again.

## Speed

- **Thread waits (`ntsync`), since desk-451.** Threads of a Windows game wait for each other all the time. Proton 11 lets the kernel do that through `/dev/ntsync`; our module adds it to the headset's 4.19 kernel. Before, every wait went through one process (`wineserver`). Is it on? `dmesg | grep "thread waits"` says `in the kernel (ntsync)`. If a game hangs or closes since then, try the launch options `PROTON_NO_NTSYNC=1 %command%`. To turn it off for all games: `sudo touch /var/lib/q2/nontsync`, then restart.
- **Try per game: `FEX_TSOENABLED=0 %command%`** as launch options. PC processors keep memory accesses in a stricter order than ARM ones, and FEX imitates that, which costs speed in every game. This turns it off. It can make a game crash, hang or save wrong data, so back up your save first and take it out again if anything is odd. Don't use it in online games. Valve's other FEX settings are already the fast ones.
- **Try per game: `q2fdm lo %command%`** (foveation, since desk-452; not yet tried on a headset). The middle of the view stays sharp and the edges, which the lenses blur anyway, are drawn coarser, so the graphics chip has less to do. `med` and `hi` go further. It uses Valve's own layer from SteamOS and is made for OpenXR games; `/var/log/q2/proton-fix.txt` says `foveation of game ...: lo`, or that this SteamOS doesn't have the layer. On a Steam Frame, Beat Saber's graphics time went from 4.8 to 4.2 ms with [another project's foveation](https://github.com/DaVarga/bs-arm64). If a game hangs at the start or shows odd colours, take it out again. Take it out too before you go back to an older image: without `q2fdm` the game doesn't start.

## The Ruby fix

**Which games:** anything built on Ruby for Windows. That's RPG Maker XP, VX and VX Ace games and mkxp-based games such as OneShot. They close right after you start them, with no error message.

**Why:** at startup, Ruby looks for a private table inside the C runtime. It reads the machine code of the `_isatty` function in `ucrtbase.dll` and searches for a specific pattern: `lea rdx,[rip+X]`, then `add rsp,N; ret`. Wine's x86-64 `ucrtbase.dll` contains an `_isatty` written to match that pattern, with the comment "needed for Ruby runtime" in `dlls/msvcrt/file.c`. But that code is switched off for ARM64EC builds. In ARM64 Proton, x86-64 programs get a 16-byte jump stub instead. Ruby doesn't find the pattern and quits with exit code 1. **This also affects the Steam Frame.** As of October 2026 it's the same in Valve's newest Wine branch.

**The fix:** before a game starts, `q2rubyfix` (in `image/src/prof/`) patches Proton's `files/lib/wine/aarch64-windows/ucrtbase.dll` once:

1. It writes 17 bytes of x86-64 code into unused space at the end of the file's x86-64 thunk section (`.hexpthk`):
   ```
   jmp  <the original _isatty thunk>     ; all that actually runs
   lea  rdx,[rip+<the file table>]       ; only read by Ruby
   add  rsp,0x28
   ret
   ```
2. It points the `_isatty` entry of the x86-64 (ARM64EC) export table at that code. The ARM64 export table, used by Wine's own programs, isn't touched.
3. It reads the table address from the ARM64EC code of `_get_osfhandle`, and checks the result with a copy of Ruby's own search before writing anything.

The original file is kept next to it as `ucrtbase.dll.q2orig`. If Proton is updated, the fix is applied again at the next start. "Verify integrity of tool files" on Proton in Steam undoes it. Create `/var/lib/q2/norubyfix` to stop it.

This should really be fixed in Proton itself, by giving Wine's ARM64EC build the same x86-64 `_isatty`. If you report it to Valve, link this page.

### Things that don't work for this (so you don't have to try them)

Each of these was tried, and each one fails for a different reason:

- **Microsoft's x64 `ucrtbase.dll` next to the game:** Wine loads `ucrtbase` from the prefix's `system32` (API sets resolve there), so a copy in the game folder is never used.
- **Microsoft's x64 `ucrtbase.dll` in `system32`:** Wine's own helper programs (wineboot and others) are ARM64 programs and can't load an x64 DLL (`c000007b`). The prefix stops starting.
- **A per-program DLL override:** with an x64 file in `system32`, Wine looks for the built-in copy in `x86_64-windows`. ARM64 programs can't load that either.

If you ran one of the test builds from 312 or 313, the launcher repairs the prefix by itself (`q2ucrt`).

## Game logs

With `/var/lib/q2/gamelog`, `q2launchwrap` runs Proton with `PROTON_LOG` on and saves a shortened log after the game exits. It's `proton-log.txt` in the logs ([TROUBLESHOOTING.md](TROUBLESHOOTING.md)). It contains the start of the log, every error and process line, and the end of the log. For every process that ended with an error code, it also has that process's last 700 lines.

To log more, set the game's launch options, for example `PROTON_LOG=+process,+wgl,+opengl %command%` for OpenGL problems.

The full logs stay on the headset in `~/q2proton/steam-<AppID>.log`.
