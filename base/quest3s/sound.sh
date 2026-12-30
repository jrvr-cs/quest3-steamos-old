#!/bin/sh
# /opt/q3s/sound (q3s-sound.service): starts the ADSP with the two Meta programs its audio part waits for, then plays
# what comes into the pipe /run/q3s-sound (48 kHz, stereo, 16 bit).
A=/opt/q3s/android
L() { echo "$*"; [ ! -e /opt/q3s/quest3 ] || echo "q3s-sound: $*" > /dev/kmsg; }
if [ -e /opt/q3s/quest3 ]; then
  i=0; until [ -e /run/q3s/extras.ready ]; do i=$((i+1)); [ $i -gt 600 ] && { L "no files for charging and sound from the PC"; exit 0; }; sleep 1; done
  L "starting the audio processor"
fi
in_android() { LD_LIBRARY_PATH=/vendor/lib64:/system/lib64 exec chroot $A "$@"; }
mkdir -p $A/dev $A/sys $A/proc $A/data/vendor/audio
for d in dev sys proc; do mountpoint -q $A/$d || mount --rbind /$d $A/$d; done
mkdir -p $A/vendor/firmware; cp /opt/q3s/firmware/*.jsn $A/vendor/firmware/
chmod 666 /dev/adsprpc-smd* /dev/dma_heap/*; chmod 644 /dev/urandom /dev/random
# the kernel holds the sound card back until the microphones' lock has a driver: give it one that does nothing
D=/sys/bus/platform/devices/vendor:sensorlock
[ -e /opt/q3s/quest3 ] || [ -e $D/driver ] || { echo alarmtimer > $D/driver_override; echo vendor:sensorlock > /sys/bus/platform/drivers_probe; }

state=/sys/class/remoteproc/remoteproc0/state
spf=/sys/bus/platform/drivers/spf-core-platform
spf_node=soc:spf_core_platform
deferred=
in_android /vendor/bin/pd-mapper &
if [ -e /opt/q3s/quest3 ]; then
  # An APM request during GLINK bring-up can stall both the audio DSP
  # and the PMIC channels. Attach the SPF driver after the charger appears.
  if ! grep -qx running "$state" && [ -e "$spf/$spf_node" ]; then
    if printf '%s' "$spf_node" > "$spf/unbind"; then
      deferred=1
    fi
  fi
  in_android /vendor/bin/audioadsprpcd audiopd &
fi
sleep 1
grep -qx running "$state" || echo 1 > /sys/kernel/boot_adsp/boot
if [ -n "$deferred" ]; then
  i=0
  until [ -r /sys/class/power_supply/usb/input_current_limit ] || [ "$i" -ge 12 ]; do
    sleep 1
    i=$((i+1))
  done
  L "starting the audio service probe after waiting ${i}s for the charger"
  printf '%s' "$spf_node" > "$spf/bind" || L "could not rebind the audio service driver"
else
  sleep 3
fi
L "audio processor: $(cat "$state")"
if [ ! -e /opt/q3s/quest3 ]; then
  in_android /vendor/bin/audioadsprpcd audiopd &
fi
i=0
limit=20
[ ! -e /opt/q3s/quest3 ] || limit=40
until grep -q '^ *0 ' /proc/asound/cards; do
  sleep 1
  i=$((i+1))
  if [ "$i" -eq "$limit" ]; then
    L "no sound card; waiting for: $(cat /sys/kernel/debug/devices_deferred 2>/dev/null | tr '\n\t' '| ' | cut -c1-600)"
    [ -e /opt/q3s/quest3 ] || exit 1
  fi
done
L "sound card: $(sed -n '1p' /proc/asound/cards)"
T=/system/bin/tinymix; [ -e $A$T ] || T=/vendor/bin/tinymix
mix() { if [ -e $A$T ]; then ( in_android $T "$@" ); else amixer -q -c 0 cset "name=$1" "$2"; fi > /dev/null || L "mixer: $1 was not set"; }
for s in Left Right; do mix "${s}Spk DAI Sel Mux" $s; mix "${s}Spk Speaker Volume" 3; mix "${s}Spk Digital Volume" 127; done
P=/run/q3s-sound; [ -p $P ] || mkfifo -m 666 $P
L "ready: $P"
if [ -e /opt/q3s/quest3 ]; then   # the headphone jack; its amplifier's volume follows the headphones' resistance (the driver)
  mix "AK4333 PLL Mode" PLL_BICK_MODE; mix "AK4333 BCLK Frequency" 32fs; mix "AK4333 HPL Mixer LDACL" 1; mix "AK4333 HPR Mixer RDACR" 1
  amixer -c 0 cget iface=CARD,name='AK4333 Headphone Jack' > /dev/null 2>&1 || L "the headphone jack does not say whether something is plugged in"
fi
plugged() { amixer -c 0 cget iface=CARD,name='AK4333 Headphone Jack' 2>/dev/null | grep -q values=on && echo headphones || echo speakers; }
WAS= BROKEN=
[ -e /opt/q3s/quest3 ] && while :; do
  IN=$(plugged); [ "$IN" = "$WAS" ] || { L "sound goes to the $IN"; WAS=$IN; BROKEN=; }
  TO=$IN; [ -z "$BROKEN" ] || TO=speakers
  ( while sleep 1; [ "$(plugged)" = "$IN" ]; do :; done; pkill -TERM -x q3stone ) & CHANGE=$!
  ( in_android /vendor/bin/q3stone $TO ) < $P 2>&1 | tee /var/log/q3s/sound.log | grep -E '^(agm_|no |[0-9]+ (of|connections))|dlopen|CANNOT LINK| E ' | grep -v ': 0$' |
    awk 'n++ < 25' | while read -r l; do L "$l"; done
  kill $CHANGE 2>/dev/null
  grep -q 'buffers refused' /var/log/q3s/sound.log || { [ $TO = speakers ] || { L "the headphones do not work yet, the speakers go on"; BROKEN=1; }; sleep 3; }
done
while :; do ( in_android /vendor/bin/q3stone - 0.1 ) < $P 2>&1 | grep -E "refused|: -"; done
