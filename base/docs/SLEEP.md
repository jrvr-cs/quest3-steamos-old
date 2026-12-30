# Sleep mode on Quest 2 (hollywood)

**A tap on the power button puts the headset to sleep, the next press wakes it** (desk-435). Steam's Sleep button does the
same. Checked with simulations and, in CI, with real Linux processes; **not tried on a headset yet**.

This is a *standby*: the kernel itself stays awake, because nobody has seen the Quest 2 come back from a real kernel suspend
under SteamOS yet (that one is the separate experiment [below](#2-experimental-deep-suspend-allowsuspend-without-sleepstandby-or-manual-sudo-q2sleep-deep)).
It uses less than an idle headset, but more than Quest OS asleep; how much has not been measured.

To switch sleep off: `sudo rm /var/lib/q2/sleepstandby` and restart (it stays off). A tap then opens the SteamVR menu, as
before desk-435. To keep sleep in Steam's menu but have the tap open the SteamVR menu: `sudo touch /var/lib/q2/tapmenu`.
Both volume buttons pressed together briefly open the menu either way.

## Modes

### 1. Standby (`sleepstandby`, on by default, or manual `sudo q2sleep standby`)

Going to sleep, in this order:

1. **Screen off.** `q2kmsd` gets `PAUSE` on `/run/q2kms-ctl.sock` and disables the display planes only (no `ALLOW_MODESET`, CRTC
   and panel timing stay active, so no DSI off/on). While blanked it refuses `HZ` and new VR connections and answers `S k`
   (skipped) to frames. The backlight goes to 0. If neither works, sleep is refused and nothing else is touched.
2. **Sound muted**, if it was not already (`sleepnomute` = leave it alone).
3. **Steam, SteamVR, games and Android apps stopped** with `SIGSTOP`: everything of user `steamos` and of its containers.
   Left running: sound servers, message buses, logins and terminals, system services and Meta's tracking (`sleepnofreeze` =
   stop nothing). They go on where they were. Network connections may have timed out by then, so an online game can drop out.
4. **GPU allowed to power down** (`force_clk_on`, `force_bus_on`, `force_rail_on`, `idle_timer`; `init` keeps it on for VR).

Tracking keeps running, so the picture is right immediately after waking. `echo 600 > /var/lib/q2/sleeptracking` stops it (and
slows the memory bus) after 600 s asleep to save more power; it then needs a while to start again on waking.

**Waking:** power or volume button, `sudo q2sleep wake`, `SIGTERM`, after `sleeptimeout` seconds if that is set, or putting the
headset on if `sleepprox` exists. The press that wakes it does nothing else. Holding power for 8 s still forces it off.
Everything is then put back in the opposite order, whatever ended the sleep. The changes are also noted in
`/run/q2sleep/restore.json` before they are made: if `q2sleep` itself is killed, `q2sleep recover` (`ExecStopPost=` of the
service) or the next sleep restores them.

**Battery:** at 5 % while discharging, the headset is shut down properly. `sleepoff` = hours asleep on battery after which it
is shut down as well (default: never).

**Sleep when taken off** (`echo 60 > /var/lib/q2/autosleep` + restart = after 60 s): `q2-autosleep.service` reads the proximity
sensor while Meta's tracking runs. Off by default, like `sleepprox`, since the sensor has not been tested under SteamOS. It does
nothing until the sensor has reported the headset on a head once.

| File in `/var/lib/q2` | Meaning |
| --- | --- |
| `sleepstandby` | Sleep allowed (made once by `init`, with the marker `defaults435`) |
| `tapmenu` | A tap on the power button opens the SteamVR menu instead of sleeping |
| `sleeptimeout` | Wake by itself after this many seconds (at least 15; default: never) |
| `sleeptracking` | Stop tracking after this many seconds asleep (default: never) |
| `sleepoff` | Shut down after this many hours asleep on battery (default: never) |
| `sleepprox` | Wake when the headset is put on |
| `autosleep` | Sleep this many seconds after it was taken off (at least 5) |
| `sleepnofreeze`, `sleepnomute` | Leave the apps running / the sound on |

How it fits together: `init` writes `/usr/bin/q2sleep` (source: `image/src/prof/q2sleep`), `AllowSuspend=yes` and a
`systemd-suspend.service.d/q2-sleep.conf` that runs `q2sleep systemd` instead of a kernel suspend. `q2kmsd` leaves `sleep.target`
and `suspend.target` unmasked and `q2island.sh` holds no sleep inhibitor when `sleepstandby` or `allowsuspend` existed as they
started. `/run/q2sleep/ignore` holds the PID of the running `q2sleep`, which tells `q2buttons` that a press only wakes; it counts
only while that process lives. NetworkManager takes Wi-Fi down for the time asleep, so SSH drops.

If it does not wake: hold power for 8 s. From serial: `sudo q2sleep wake`, `sudo q2sleep recover`, `sudo q2kms on`.
Log: `/var/log/q2/sleep.txt`; `q2sleep status` shows settings and state.

### For one run, without files

As root (`sudo Q2SLEEP_TIMEOUT=60 q2sleep standby`), like the files of the same name: `Q2SLEEP_TIMEOUT=<seconds>` (deep: 20..1800),
`Q2SLEEP_PROX=1`, `Q2SLEEP_NOMUTE=1`, `Q2SLEEP_NOFREEZE=1`; for deep also `Q2SLEEP_MODE=deep|s2idle`, `Q2SLEEP_SLEEPBT_OFF=1`,
`Q2SLEEP_NOBT=1` (no Bluetooth re-attach). `q2sleep systemd` still picks its mode by the files only.

### 2. Experimental deep suspend (`allowsuspend` without `sleepstandby`, or manual `sudo q2sleep deep`)

**UNVERIFIED on hardware. Never flash an image for deep tests - use RAM-only `fastboot boot`.**

`q2sleep deep` performs real kernel `mem` suspend through `/usr/lib/systemd/systemd-sleep suspend`:

1. Preflight (before stopping tracking; any failure exits cleanly with `rc=2` without suspending):
   - checks `/sys/power/state` offers `mem`, `/sys/power/mem_sleep` offers `deep` (or `s2idle` from `sleepmode`), `/sys/power/autosleep` is `off`, and `systemd-sleep` exists;
   - refuses if `q2-testguard.service` is active (`q2_test=1` boots): its 90 s D-state watchdog could sysrq-reboot after a suspend;
   - checks for open `/dev/ttyHS*` file descriptors (`q2btattach` holds `/dev/ttyHS0` open forever after `TIOCSETD`):
     kernel `qcom_geni_serial_sys_suspend_noirq` returns `-EBUSY` when `state->pm_state == UART_PM_STATE_ON`, which aborts
     suspend at `suspend_noirq`. Without `sleepbt_off` deep refuses with instructions. For RAM tests with zero BT cleanup
     needed, `Q2SLEEP_SLEEPBT_OFF=1` is the no-persistent-file option. (`/var/lib/q2/nobt` also keeps `ttyHS0` closed, but
     `/usr/bin/q2bt` only checks it when BT starts (`init:6766`), so adding it after boot does not close an already-open
     `ttyHS0`; it persists across reboots until deleted.) With `sleepbt_off` it stops `bluetooth.service` and SIGTERM/SIGKILLs `ttyHS*` holders
     until UART fds are verified closed (refuses `rc=2` if still open). On resume it restarts `q2btattach /dev/ttyHS0 8`
     directly (best-effort, never `q2bt`, avoiding `q2bt.lock` and the `desk-349` Wi-Fi/BT wake freeze path) and starts
     `bluetooth.service`, unless `nobt` is set.
   - selects `MemorySleepMode` in `/sys/power/mem_sleep` and verifies `[mode]` read-back (restored to its previous value
     in `finally`) and writes a temporary `/run/systemd/sleep.conf.d/zz-q2sleep.conf` (`AllowSuspend=yes`, `SuspendState=mem`,
     `MemorySleepMode=<mode>`; `q2-nosuspend.conf` sets only `AllowSuspend*`/`AllowHibernation*`/`AllowSuspendThenHibernate*`
     and never overrides `SuspendState`/`MemorySleepMode`; `zz-q2sleep.conf` is deleted in `finally`).
   - logs `/sys/power/wake_lock`, `/sys/power/wakeup_count` and `/sys/power/suspend_stats/*` before suspend.
2. Arms the **RTC self-wake safety timer** on `rtc0` (`/sys/class/rtc/rtc0/wakealarm`: write `0` to clear any existing
   alarm, then `+N` seconds so it uses the RTC hardware clock directly and is immune to wall-clock skew; read-back must
   be non-empty/enabled. Fallback: `/dev/rtc0` `RTC_WKALM_SET` / `RTC_WKALM_RD` ioctls verified by `RTC_WKALM_RD`).
   Default timeout: `sleeptimeout` or 120 s (clamped 20..1800 s). **Deep refuses to suspend if no RTC alarm can be armed
   and verified.** The alarm is always cleared in `finally`.
3. Stops `q2-island.service` cleanly (`systemctl stop`, up to 85 s vs unit `TimeoutStopSec=60`). This closes SyncBoss
   stream handles and `powerstate0`, runs `q2island-inner` cleanup (read-only unmounts and loop/dm detach) and powers
   down the MCU cleanly. With `streaming_client_count == 0` across suspend, kernel `syncboss_suspend` and
   `do_syncboss_resume_work` do no stream restart.
4. Optional `/var/lib/q2/sleepprox` (proximity wake):
   - Reads `PROX_PS_CAL_VERSION`, `PROX_PS_CANC`, `PROX_PS_THDL`, `PROX_PS_THDH` from `persist` via `losetup -r -f --show`
     and `mount -t ext4 -o ro,noload`, validating each is 1..15 bytes of decimal u32 like kernel `read_cal_int`. Unmounts
     and detaches the loop immediately - nothing from `persist` stays mounted during suspend.
   - If calibration is missing or invalid it **does not open `powerstate0`** (so the kernel's sticky `prox_cal_read_attempted`
     flag is not poisoned for this boot) and falls back to power-button + RTC wake.
   - Temporarily sets `/sys/class/firmware/timeout` to 30 (restored right after `open()`), serves only those 4 names via
     `/sys/class/firmware/*/loading`+`data` (everything else gets `-1`), and opens `/dev/syncboss_powerstate0`. On hollywood
     (`hollywood-syncboss.dtsi:186-189` sets `meta,syncboss-has-prox` and omits `meta,syncboss-has-no-prox-on-enable`, so
     `requires_prox_on_enable == true`, `syncboss_powerstate.c:209-231,521-527`) that first open calls `enable_mcu` (regulators
     on, `mcu_client_count` 0->1), loads cal once (`prox_cal_read_attempted` latches only after our validated values are
     served), briefly enables stream to push prox config/cal + `PROX_ENABLE` and disables stream again (`disable_stream`
     sends the MCU sleep command and waits for sleep, leaving `streaming_client_count == 0` and `mcu_client_count == 1` so
     regulators stay on while the MCU sleeps with prox wake armed). Our fd stays open across suspend with
     `streaming_client_count == 0` and no SyncBoss lock held. On resume the fd is closed **before** restarting island so
     prox is disabled and the MCU resets/powers down cleanly first.
5. Runs `systemd-sleep suspend` (runs `/usr/lib/systemd/system-sleep` hooks including `00-ledcontrol.sh` and writes `mem`
   to `/sys/power/state`). On return it logs `systemd-sleep` rc/stdout/stderr, `suspend_stats` deltas, and kernel PM/wake
   `dmesg` lines to `/var/log/q2/sleep-dmesg.txt`.
6. Restore in `finally` (each step isolated): clear RTC alarm; close prox fd; restore `mem_sleep`; remove runtime
   drop-in; best-effort BT re-attach if `sleepbt_off` was used; if island was stopped by us, remove `/run/q2island.done`
   (**required** - `q2island-wait` exits 0 immediately when that file exists) and `systemctl start --no-block
   q2-island.service`; keep button-ignore for 1.5 s cooldown, then remove `/run/q2sleep/ignore`.

In deep mode `q2sleep` does **not** pre-blank `q2kmsd` planes: SDE KMS's own `sde_kms_pm_suspend` / `sde_kms_pm_resume`
saves and restores the DRM state via `drm_atomic_helper_duplicate_state` / `commit_duplicated_state`.

### Wake sources for deep sleep (kernel facts on 5cbc)

- **Power button**: `qpnp-power-on.c` calls `enable_irq_wake(cfg->state_irq)` at probe (line 1352) and `device_init_wakeup`
  (line 1741). Wake IRQs armed during suspend call `pm_system_irq_wakeup` -> `pm_system_wakeup` (`kernel/irq/pm.c:23`).
- **RTC alarm**: `rtc-pm8xxx.c` calls `device_init_wakeup` (line 534) and `enable_irq_wake` in suspend;
  `pm8xxx_rtc_set_alarm` writes PMIC alarm registers and `alarm_en` directly.
- **Proximity (optional, `sleepprox`)**: SyncBoss `ready-gpios` IRQ has `irq_set_irq_wake(ready_irq, 1)` and
  `device_init_wakeup` (`syncboss_spi_core.c:2016,2036`), `isr_data_ready` calls `pm_wakeup_event` (line 1680). Note
  `eat_prox_on_events` (`syncboss_powerstate.c:263-276,395-412`) only filters userspace `miscfifo` events, not hardware
  IRQ wake, and `STREAMING_SUSPENDING` (the event that latches it) is not emitted when `streaming_client_count == 0`
  (`syncboss_spi_core.c:2114-2119`). Still start with the proximity sensor **uncovered** (`PROX_OFF`) so state is
  unambiguous: verify tracking/prox active before sleeping -> uncover -> sleep -> cover to wake.
- Last-resort hardware recovery: holding power ~10 s triggers PMIC hardware reset regardless of kernel state. RAM-only
  `fastboot boot` does not change active slot or `misc`, so after any reset the headset boots its previously flashed
  `boot_a` normally. `/var/lib/q2` flags on userdata persist across reboots until deleted - delete flags to return to
  default sleep refusal.

Also note: if the headset stays tethered to a PC over USB-C during deep sleep, USB host traffic can cause an immediate
USB wakeup. Test untethered on battery (logs go to `/var/log/q2/sleep.txt` and `/var/log/q2/sleep-dmesg.txt` and survive
reboot), or use serial to watch live `dmesg` knowing USB may wake the device. Do not boot deep tests with `q2_test=1`.

**Do not trust "no hang" alone as proof of SoC suspend.** On 5cbc `lpm_suspend_enter` (`lpm-levels.c:1728-1766`) always
returns `0` even when `psci_enter_sleep` fails (or prints `Failed suspend` and returns `0` when `idx < 0`). Verify a real
suspend from: `/sys/power/suspend_stats/success` (and `fail`/`last_failed_dev`/`last_failed_step`) deltas, wall-clock
vs monotonic jump across `systemd-sleep`, and kernel PM lines in `/var/log/q2/sleep-dmesg.txt` (`PM: suspend entry` ->
`PM: suspend exit`, absence of `Failed suspend` / `suspend_noirq` `-EBUSY` aborts).

## Island `fwloader` prox calibration fix

`/vendor/firmware/PROX_PS_*` are symlinks to `/persist/PROX_PS_*`. Outside the Android chroot those absolute symlink
targets do not resolve on the host root, so island's `fwloader` previously answered `-1` to `PROX_PS_*` firmware requests,
and kernel `prox_cal_read_attempted` cached `prox_canc = thdl = thdh = -1` permanently for that boot
(`syncboss_powerstate.c:104-107,529-531`). Adding `$R/persist/$n` to `fwloader`'s candidate paths lets first open load the
real calibration from the read-only persist mount.

## Back to the defaults

```
cd /var/lib/q2 && sudo rm -f allowsuspend tapmenu autosleep sleepprox sleepbt_off sleepnomute sleepnofreeze sleepmode sleeptimeout sleeptracking sleepoff defaults435
sudo reboot
```

Without `defaults435`, `init` makes `sleepstandby` again. For the deep test instead: remove `sleepstandby`, create `allowsuspend`.
Delete `/var/lib/q2/nobt` only if you created it for these tests and want Bluetooth back. `init` rewrites `sleep.conf.d`, the
`systemd-suspend.service.d` drop-in and `/usr/bin/q2sleep` on every boot, so changes to those files do not last.
