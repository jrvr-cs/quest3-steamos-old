#!/bin/sh
# /opt/q3s/hardware (q3s-hardware.service): battery, Wi-Fi and Bluetooth.
if [ -e /opt/q3s/quest3 ]; then
  # a newer way of the kernel's to choose what goes out of memory: it needs much less processor time for that
  G=/sys/kernel/mm/lru_gen/enabled; [ ! -e $G ] || [ -e /var/lib/q3s/nolrugen ] || echo y > $G
  echo "q3s-power: memory: newer page ageing $(cat $G 2>/dev/null || echo 'not there'), compressed with $(sed 's/.*\[\(.*\)\].*/\1/' /sys/block/zram0/comp_algorithm 2>/dev/null)" > /dev/kmsg
( n=0; while :; do
  PS=/sys/class/power_supply
  U=$PS/usb
  # The PMIC battery appears only after ADSP boot. Hide that duplicate from
  # UPower once it exists so the desktop keeps the fuel gauge and USB source.
  if [ -z "$filtered" ] && [ -r "$PS/bq27z561-0/capacity" ] && [ -r "$PS/battery/capacity" ]; then
    reported=$(readlink -f "$PS/battery")
    if [ -d "$reported" ]; then
      dropin=/run/systemd/system/upower.service.d
      mkdir -p "$dropin"
      if printf '[Service]\nInaccessiblePaths=-%s\n' "$reported" > "$dropin/90-quest3-battery.conf"; then
        systemctl daemon-reload && systemctl --no-block try-restart upower.service && filtered=1
      fi
    fi
  fi
  speed=$(cat /sys/class/udc/*/current_speed 2>/dev/null)
  # Raise the initial SDP limit only on an enumerated data port. Leave
  # USB-C/PD and charging ports at the limit negotiated by the charger.
  case $(cat "$U/usb_type" 2>/dev/null) in
    *'[SDP]'*|SDP)
      case "$speed" in super*) want=900000 ;; high-speed) want=500000 ;; *) want= ;; esac
      have=$(cat "$U/input_current_limit" 2>/dev/null)
      case "$have" in
        ''|*[!0-9]*) ;;
        *) if [ -n "$want" ] && [ "$have" -lt "$want" ] && [ "$(cat /sys/class/udc/*/state 2>/dev/null)" = configured ]; then
             if printf '%s\n' "$want" > "$U/input_current_limit"; then
               echo "q3s-power: USB $speed, input limit $(cat "$U/input_current_limit") uA" > /dev/kmsg
             fi
           fi ;;
      esac ;;
  esac
  n=$((n + 1))
  g=$(stat -c %Y /tmp/q3game.txt 2>/dev/null || echo 0); [ $((n % 2)) = 1 ] || [ $(($(date +%s) - g)) -gt 15 ] || echo "q3s-game: $(head -c 300 /tmp/q3game.txt | tr '\n' ' ')" > /dev/kmsg
  [ $((n % 6)) = 1 ] || { sleep 10; continue; }
  online=0
  for p in "$U" "$PS"/ucsi-source-psy-*; do
    case $(cat "$p/online" 2>/dev/null) in 1|2) online=1; break ;; esac
  done
  echo "q3s-power: USB $speed (the headset can do $(cat /sys/class/udc/*/maximum_speed 2>/dev/null)) external_power=$online battery=$(cat "$PS/bq27z561-0/status" 2>/dev/null)" > /dev/kmsg
  for p in /sys/class/power_supply/*; do echo "q3s-power: ${p##*/} $(cat $p/capacity 2>/dev/null)% $(cat $p/status 2>/dev/null) $(cat $p/current_now 2>/dev/null) uA $(cat $p/online 2>/dev/null) $(cat $p/usb_type 2>/dev/null)" > /dev/kmsg; done
  g=$PS/bq27z561-0; now=$(cat $g/current_now 2>/dev/null | tr -cd 0-9); gives=$(cat "$U/current_now" 2>/dev/null | tr -cd 0-9); s=$(cat $g/status 2>/dev/null)
  if [ "$online" = 0 ]; then t='no power on the cable'
  elif [ "$s" = Discharging ]; then t="the cable gives $((${gives:-0} / 1000)) mA, which is less than SteamOS uses: the battery loses $((${now:-0} / 1000)) mA"
  else t="$s with $((${now:-0} / 1000)) mA, the cable gives $((${gives:-0} / 1000)) mA"; fi
  echo "q3s-battery: $(cat $g/capacity 2>/dev/null)%, $t" > /dev/kmsg
  [ ! -e /opt/q3s/quest3 ] || for f in /sys/class/drm/card*/{blu_max_overlap_us,blu_current_duty_cycle,backlight_timing,vsync_timing,measured_fps}; do [ ! -e "$f" ] || echo "q3s-power: ${f##*/} $(timeout 1 cat "$f" 2>/dev/null | tr '\n' ' ' | cut -c1-150)" > /dev/kmsg; done
  # what the power goes to: the GPU's and the processor's clocks, and the busiest programs of one second (percent of one core)
  echo "q3s-power: GPU $(cat /sys/class/kgsl/kgsl-3d0/gpu_busy_percentage 2>/dev/null) at $(($(cat /sys/class/kgsl/kgsl-3d0/gpuclk 2>/dev/null || echo 0) / 1000000)) MHz, processor $(cat /sys/devices/system/cpu/cpufreq/policy*/scaling_cur_freq 2>/dev/null | awk '{ printf "%d ", $1 / 1000 }')MHz,$(top -b -n 2 -d 1 -w 200 2>/dev/null | awk '/^ *PID/ { n++; k = 0; next } n == 2 && k++ < 7 { printf " %s %s", $12, $9 }')" > /dev/kmsg
  echo "q3s-power: memory: $(awk '/^(MemAvailable|SwapTotal|SwapFree):/ { v[$1] = $2 / 1024 } END { printf "%d MB free, %d MB compressed", v["MemAvailable:"], v["SwapTotal:"] - v["SwapFree:"] }' /proc/meminfo); most: $(ps -eo rss=,comm= | awk '{ k = $1; $1 = ""; m[$0] += k } END { for (c in m) printf "%d%s\n", m[c] / 1024, c }' | sort -rn | head -n 9 | tr '\n' ',')" > /dev/kmsg
  for z in /sys/class/thermal/thermal_zone*; do case $(cat $z/type) in sys-therm-0|chg-usr|soc-usr) echo "q3s-power: $(cat $z/type) $(cat $z/temp 2>/dev/null)" > /dev/kmsg ;; esac; done
  sleep 10; done ) & fi
for p in /sys/devices/system/cpu/cpufreq/policy*; do echo schedutil > $p/scaling_governor; done   # it starts at full speed, always

# Wi-Fi and Bluetooth are one chip. It starts with Bluetooth's half powered, and then the router does not confirm any of Wi-Fi's
# messages. Once Wi-Fi has connected with that half off, both work together.
bt() { for r in /sys/class/rfkill/*; do [ "$(cat $r/name)" != bt_power ] || echo $1 > $r/soft; done; }
bt 1

# Without this file the driver makes up a new address at every start. Steam ties a saved network to the address, so it never joined
# again. (The driver's other way in, debugfs cnss_utils/mac_address, refuses every address.) It starts like the driver's own: from 02,
# which it keeps for its other interfaces, it would make 00.
M=/var/lib/q3s/wlan_mac.bin
[ -s $M ] || printf 'Intf0MacAddress=00037f%s\nEND\n' "$(od -An -N3 -tx1 /dev/urandom | tr -d ' ')" > $M
cp $M /opt/q3s/firmware/wlan/qca_cld/

# Bluetooth's address is in this file, and it is 00:00:00:00:5A:AD in every headset. Its own: Wi-Fi's with the last bit the other way.
B=/opt/q3s/firmware/qca; m=$(sed -n 's/.*=00037f//p' $M)
if [ ${#m} = 6 ] && [ "$(od -An -tx1 -j80 -N4 $B/hpnv21.bin)" = " 02 00 06 00" ]; then   # setting 2 (the address), 6 bytes, last byte first
  cp --remove-destination $B/hpnv21.bin $B/htnv21.bin
  printf "\\x$(printf %02x $((0x${m#????} ^ 1)))\\x$(echo $m | cut -c3-4)\\x$(echo $m | cut -c1-2)\\x7f\\x03\\x00" | dd of=$B/htnv21.bin bs=1 seek=92 conv=notrunc 2>/dev/null
fi

# Android tells the Wi-Fi driver this way that its firmware can be read now
echo 1 > /sys/devices/platform/soc/b0000000.qcom,cnss-qca6490/fs_ready
i=0; until [ -e /sys/class/net/wlan0 ]; do i=$((i+1)); [ $i -gt 30 ] && { echo "no wlan0"; break; }; sleep 1; done

i=0; until nmcli -t -f DEVICE,STATE dev 2>/dev/null | grep -q '^wlan0:connected'; do i=$((i+1)); [ $i -gt 30 ] && { echo "Wi-Fi is not connected"; break; }; sleep 1; done

# What a PC's USB port gives; the charger starts at 100 mA. The ADSP makes this file, 17 s after the start. A wall charger agrees on more.
u=/sys/class/power_supply/usb
[ ! -e /opt/q3s/quest3 ] && [ "$(cat $u/online)" = 1 ] && [ "$(cat $u/input_current_limit)" -lt 500000 ] && echo 500000 > $u/input_current_limit

# Quest 3: on while /var/lib/q3s/bluetooth exists (the PC window's button).  The chip can stop answering when it is switched off and on; an
# older kernel then crashed while it saved the chip's memory.  This one counts it (stalls), and only the chip is started again here.
if [ -e /opt/q3s/quest3 ]; then
  K() { echo "q3s-hardware: Bluetooth $*" > /dev/kmsg; }
  F=/var/lib/q3s/bluetooth; H=/sys/kernel/debug/bluetooth/hci0; tries=0; p=""
  mountpoint -q /sys/kernel/debug || mount -t debugfs debugfs /sys/kernel/debug
  off() { [ -z "$p" ] || { kill $p; wait $p; }; p=""; bt 1; }
  ill() {
    kill -0 $p 2>/dev/null || { why="lost its program"; return 0; }
    [ "$(cat $H/ibs/stalls 2>/dev/null || echo 0)" = 0 ] || { why="stopped answering"; return 0; }
    [ ! -d $H ] || [ -e $H/ibs/stalls ] || [ $(($(date +%s) - since)) -lt 40 ] || { why="did not start"; return 0; }
    return 1
  }
  [ -e $F ] || K "is off (the PC window switches it on)"
  while :; do
    if [ ! -e $F ]; then [ -z "$p" ] || { off; K "is off"; }; tries=0; sleep 2; continue; fi
    if [ -n "$p" ]; then
      ill || { sleep 2; continue; }
      off; tries=$((tries + 1))
      [ $tries -lt 6 ] || { rm -f $F; K "$why again and again, it is off now"; continue; }
      K "$why, starting it again ($tries)"; sleep 2
    fi
    grep -q adv_refused /proc/kallsyms || { rm -f $F; K "stays off: it needs the newer kernel (parts.zip, see README)"; continue; }
    bt 0; sleep 1; since=$(date +%s)
    /usr/bin/q3sbtattach /dev/ttyHS0 8 & p=$!
    [ $tries != 0 ] || K "is on"
    sleep 2
  done
fi
bt 0; sleep 1
exec /usr/bin/q3sbtattach /dev/ttyHS0 8
