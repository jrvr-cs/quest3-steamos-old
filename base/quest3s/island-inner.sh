#!/bin/bash
# Quest 3S: Meta's own head and controller tracking next to SteamOS.
#   bash /opt/q3s/meta/island-inner.sh        75 s test with a report
#   bash /opt/q3s/meta/island-inner.sh live   runs until it is stopped; the pose goes to /dev/shm/q2pose, which SteamVR's driver reads
#   stop: systemctl stop q3s-meta             log folder: /var/log/q3s/island-<date>
# Meta's programs run in a small Android root in RAM: their files from /opt/q3s/meta (quest3s/pack_island.py), copies of the
# headset's calibration from /opt/q3s/persist, only the device files listed below, and a read-only /sys. No disk of the headset
# is reachable from there, and no chip may get firmware from it: see "firmware blocks".
set -u
M=$(dirname "$(readlink -f "$0")")
MODE=${1:-test}
if [ "${2:-}" != inside ]; then
  # systemd gives this its own mounts and kills everything in it when the script ends, however that happens
  RUN=(systemd-run --unit q3s-meta --collect -p PrivateMounts=yes -p KillMode=mixed -p TimeoutStopSec=30
    -p LimitNOFILE=32768 -p LimitMEMLOCK=infinity -p Nice=-10)
  [ "$MODE" = live ] && exec "${RUN[@]}" /bin/bash "$M/island-inner.sh" live inside
  "${RUN[@]}" --wait --pipe -p RuntimeMaxSec=400 /bin/bash "$M/island-inner.sh" test inside; rc=$?
  fuser -v /dev/syncboss* 2>&1 && echo "still in use: restart the headset before the next test"
  exit $rc
fi

R=/run/q3s-island; P=/opt/q3s/persist; O=/var/log/q3s/island-$(date +%m%d-%H%M%S); MOST=20000000
Q3=; HW=panther; [ ! -e /opt/q3s/quest3 ] || { Q3=1; HW=eureka; }   # the Quest 3 has other files (port/q3tracking sends them) and other firmware numbers
# Quest 3: the logs lie in memory until the end. Meta's programs write them in between reading the sensors; with a download on the same
# disk a line could take so long that the sensors' queue ran over, and the program for the sensors ended itself.
SAVED=
if [ -n "$Q3" ]; then
  SAVED=$O; O=/run/q3s-log/${O##*/}; MOST=8000000
  find /var/log/q3s -maxdepth 1 -name 'island-*' -type l -delete; rm -rf /run/q3s-log/island-*; mkdir -p $O; ln -sfn $O $SAVED
  prlimit --pid $$ --core=1:1   # no picture of a crashed program's memory: it took 20 s, and tracking starts again only after it
fi
mkdir -p $R $O
log() { echo "$(date +%T.%3N) $*" | tee -a $O/run.txt; [ -z "$Q3" ] || echo "q3s-tracking: $*" | cut -c1-600 > /dev/kmsg; }
declare -A PID; LOGGERS=""
alive() { [ -n "${PID[$1]:-}" ] && kill -0 ${PID[$1]} 2>/dev/null; }

finish() {
  trap - EXIT; trap '' TERM INT HUP
  log "stopping Meta's programs"
  [ -z "${EYES:-}" ] || { kill $EYES; for i in {1..15}; do kill -0 $EYES || break; sleep .2; done; } 2>/dev/null
  for n in tracking standins sensors; do   # one after the other, so that cameras and SyncBoss are switched off in order
    alive $n && kill -TERM ${PID[$n]} && for i in {1..20}; do alive $n || break; sleep .2; done
  done
  [ ${#PID[@]} = 0 ] || kill -KILL ${PID[@]} 2>/dev/null
  sleep 1; [ -z "$LOGGERS" ] || { kill $LOGGERS; wait $LOGGERS; } 2>/dev/null
  cp $R/q2/ctl.queue $O/start-requests.txt 2>/dev/null   # services that Meta's programs wanted started; nobody does that here
  results
  log "done, log folder: ${SAVED:-$O}"
  [ -z "$SAVED" ] || { rm -f $SAVED; cp -r $O $SAVED && rm -rf $O; }
}
abort() { log "ABORT: $*"; exit 1; }

# Any sign of a firmware update stops everything at once.
FWPAT='Q2ISLAND-BLOCKED-FW|update firmware|updatefirmware\b|fw update|firmware update|flashing|swd update|spl update|captouch update|(MCU|firmware|SPL|app) version mismatch'
KPAT='(\b|_)swd(\b|_)|update_firmware|syncboss[^ ]*\.bin|_archive|pdfu'
declare -A SEEN
watchdog() {   # looks at what the logs got since the last call; a log is emptied at 20 MB (Quest 3: 8)
  local hit="" f p n
  for f in $O/*.log $O/dmesg.txt; do
    n=$(stat -c %s $f 2>/dev/null) || continue; [ $n = "${SEEN[$f]:-0}" ] && continue
    p=$FWPAT; [ $f = $O/dmesg.txt ] && p=$KPAT
    hit+=$(tail -c +$((${SEEN[$f]:-0} > 300 ? ${SEEN[$f]} - 300 : 1)) $f | LC_ALL=C grep -aiE -m3 "$p"); SEEN[$f]=$n
    [ $n -lt $MOST ] || { : > $f; SEEN[$f]=0; }
  done
  [ -z "$hit" ] && return
  [ ${#PID[@]} = 0 ] || kill -KILL ${PID[@]} 2>/dev/null
  abort "a message about firmware, everything stopped: $hit"
}

results() {
 {
  echo; echo "== results"
  # A receiver (csid, ife) raises interrupts only while a camera sends pictures.
  [ -f $O/60s/interrupts ] && awk '{s=0; for(i=2; i<=NF && $i~/^[0-9]+$/; i++) s+=$i; k=$NF" irq "$1} NR==FNR{a[k]=s; next}
    $NF~/csid|ife|sfe/ {n++; if(s>a[k]){on=on"  "k" +"s-a[k]"\n"}} END{print "camera receivers with pictures between 30 s and 60 s: "(on ? "\n"on : "NONE of "n)}' $O/30s/interrupts $O/60s/interrupts
  echo "complaints about cameras:"
  grep -hiE "no first frame|incomplete frame|failing camera|Soft restart|No Camera samples|Incompatible number of cameras" $O/sensors.log $O/logcat.log 2>/dev/null |
    sed -E 's/[0-9]{4,}/#/g' | sort | uniq -c | sort -rn | head -12
  echo "last counts:"; grep -hE "Total Frame Count|receivedFPS|Stopped\. Stats" $O/sensors.log $O/logcat.log 2>/dev/null | tail -6
  echo "tracking:"; grep -hE "^ *(Time: .*Tracking Level|Pose:)" $O/60s/tracking*.txt 2>/dev/null | head -8
 } 2>&1 | tee -a $O/run.txt
}

snapshot() {   # snapshot <name>
  local d=$O/$1 s; mkdir -p $d; cp /proc/interrupts $d/interrupts
  for s in /sys/class/regulator/*/; do echo "$(cat $s/name $s/state $s/num_users 2>/dev/null | tr '\n' ' ')"; done | grep -E "pmxr2230_l(14|8) |pm_v6d_l3 " > $d/camera-supplies.txt
  tool "$VENDOR" /system/bin/lshal debug vendor.oculus.hardware.sensors@1.0::ICameraProvider/default > $d/cameras.txt 2>&1
  tool "$SYSTEM" /system/bin/dumpsys -l > $d/services.txt 2>&1
  for s in $(grep -i tracking $d/services.txt); do tool "$SYSTEM" /system/bin/dumpsys $s > $d/tracking-${s//\//_}.txt 2>&1; done
  for s in /proc/${PID[tracking]}/task/*; do echo "$(cat $s/comm) $(cut -d' ' -f3 $s/stat) $(cat $s/wchan)"; done > $d/tracker-threads.txt 2>/dev/null
  log "snapshot $1: $(grep -hE '^ *Time: .*Tracking Level' $d/tracking*.txt | head -2 | tr -s ' ' | tr '\n' '|')"
}

ENVIRONMENT="PATH=/system/bin LD_PRELOAD=/q2/libq2island.so ANDROID_ROOT=/system ANDROID_DATA=/data"
tool() { local lp=$1; shift; timeout 10 env -i $ENVIRONMENT LD_LIBRARY_PATH=$lp /usr/bin/chroot $R "$@"; }
start() {   # start <name> <library folders> <program> [arguments]
  local n=$1 lp=$2; shift 2
  watchdog
  ( exec env -i $ENVIRONMENT LD_LIBRARY_PATH=$lp /usr/bin/chroot $R "$@" ) >> $O/$n.log 2>&1 &
  PID[$n]=$!; log "started $n: $*"; case $Q3$n in 1*servicemanager) sleep .4 ;; 1*) sleep .15 ;; *) sleep .7 ;; esac
  alive $n || abort "$n ended at once: $(tail -n 5 $O/$n.log)"
}
waitlog() {   # waitlog <name> <seconds> <text>
  for ((i=0; i<$2; i++)); do watchdog; alive $1 || abort "$1 ended: $(tail -n 8 $O/$1.log)"; grep -q "$3" $O/$1.log && return; sleep 1; done
  log "  $1 did not say \"$3\" in $2 s, going on"
}

trap finish EXIT; trap 'exit 1' TERM INT HUP
. $M/q2/paths || abort "$M is not unpacked"   # SYSTEM, VENDOR, TRACKER: where each program finds its libraries
mount --make-rprivate / || abort "own mounts"
fuser -v /dev/syncboss* > $O/users.txt 2>&1 && abort "somebody uses the SyncBoss: $(cat $O/users.txt)"
fuser -v /dev/video* /dev/media* /dev/cvp* >> $O/users.txt 2>&1 && log "in use by others: $(cat $O/users.txt)"

log "== the Android root"
D=$(dirname "$(grep -l cdsp /sys/class/remoteproc/*/name)"); DSP=$SECONDS
[ -z "$Q3" ] || grep -q running $D/state || { echo 1 > /sys/kernel/boot_cdsp/boot & }   # Quest 3: it starts while the rest gets ready
# Quest 3: what the programs use has been on its way since the start (port/q3ahead)
if [ -n "$Q3" ] && [ -e /run/systemd/system ] && systemctl is-active -q q3s-ahead 2>/dev/null; then for i in {1..300}; do [ ! -e /run/q3s-ahead.ready ] || break; sleep .1; done; fi
[ -e /run/q3s-ahead.ready ] || cat $(find $M -type f) > /dev/null   # into memory first: the disk is at the end of a USB cable, and Meta's programs have deadlines
mount -t tmpfs -o mode=755 tmpfs $R || abort tmpfs
mkdir -p $R/{system,system_ext,vendor,odm,product,apex,dev,proc,sys,data,persist,mnt/vendor,tmp,vision/insideout}
for d in system system_ext vendor odm product apex; do mount -o bind,ro $M/$d $R/$d || abort "$d"; done
cp -a $M/q2 $R/q2; ln -s /persist $R/mnt/vendor/persist
mkdir -p $R/data/vendor/misc/{tracking,sensors/{controllercal,batteryinfo,latestfwversion,serialnumber,hiddeviceinfo,camera}} \
  $R/data/{misc,local/tmp,system,tombstones,vendor/camera}; ln -s /data/vendor/misc/tracking $R/data/misc/tracking
chmod -R 777 $R/data $R/vision $R/tmp
# Copies, never the partition, and only these. Nothing of /persist/data or /persist/certificates belongs in $P.
for f in calibration/{camera,imu,rgb,af}_calibration.json calibration/dtof_calibration.bin calibration/proj_backscatter_limits.txt \
    calibration/online/online_calibration.json pulsar/pulsar_host_address.bin IPD_{MIN,MID,MAX}{,_ADC}; do
  if [ -f $P/$f ]; then mkdir -p $(dirname $R/persist/$f); cp $P/$f $R/persist/$f; else log "  not in $P: $f"; fi
done
[ -f $R/persist/calibration/camera_calibration.json ] && [ -f $R/persist/calibration/imu_calibration.json ] || log "  NO CALIBRATION: cameras can be tested, tracking will not work"

# Only these device files. Not among them: disks, TrustZone (qseecom, smcinvoke), firmware loaders, /dev/ttyACM0 (libsyncboss's second way to a SyncBoss).
mount -t tmpfs -o mode=755 tmpfs $R/dev || abort /dev
shopt -s nullglob
( cd /dev && cp -a --parents null zero full random urandom tty ptmx kmsg uhid uinput dma_heap kgsl-3d0 ashmem* sw_sync* dri/renderD* adsprpc-smd* \
    cvp* synx* media* video* v4l-subdev* syncboss* powerstate_mgr* $R/dev/ ) 2>>$O/run.txt
shopt -u nullglob
for f in syncboss0 syncboss_stream0 syncboss_control0 powerstate_mgr0 cvp adsprpc-smd synx_device kgsl-3d0 dma_heap/system media0 video0 uhid; do
  [ -e $R/dev/$f ] || log "  MISSING DEVICE: /dev/$f"; done
[ -e $R/dev/syncboss0 ] || abort "no SyncBoss driver"
mkdir $R/dev/{binderfs,socket,cpuset}; mount -t binder binder $R/dev/binderfs || abort binder
for n in binder hwbinder vndbinder; do [ -c $R/dev/binderfs/$n ] || abort "no $n"; ln -s binderfs/$n $R/dev/$n; done
for g in tracking object_tracking foreground background top-app system-background restricted camera-daemon audio-app display vr system; do   # Meta writes thread numbers there
  mkdir $R/dev/cpuset/$g; : > $R/dev/cpuset/$g/tasks; done
mount --bind /proc $R/proc || abort /proc
mount --bind /sys $R/sys && mount -o remount,bind,ro $R/sys || abort /sys
C=$(readlink -f /sys/devices/virtual/misc/syncboss0/spi/control); mount --bind $C $R$C || abort "SyncBoss settings"   # reset and transfer length
mount -t tmpfs tmpfs $R/sys/power && mkdir $R/sys/power/suspend_stats || abort /sys/power   # wake locks go nowhere, and nobody suspends the headset
for f in state wake_lock wake_unlock wakeup_count; do echo 0 > $R/sys/power/$f; done

log "== firmware blocks"
B=$(find $M /opt/q3s/firmware | grep -iE 'syncboss[^/]*\.bin|unwind-|-unwind|_archive|-archive|pdfu|coulee|caldera|hotplugd|fw_init|board_init|flashswap|ovrfwupdate')
[ -z "$B" ] || abort "firmware images or updaters are on the disk: $B"
SWD=$(readlink -f /sys/devices/virtual/misc/syncboss0/swd); [ -f "$SWD/update_firmware" ] || abort "the SWD folder is not where it should be"
for f in $(find $SWD -type f); do mount --bind /dev/null $R$f && [ "$(stat -L -c %t:%T $R$f)" = 1:3 ] || abort "cannot cover $f"; done
for f in $(find /sys/devices -name update_firmware -o -name bootload); do
  [ "$(stat -L -c %t:%T $R$f)" = 1:3 ] || ! ( : > $R$f ) 2>/dev/null || abort "$f can be written"; done
for s in 'syncboss packet' syncboss_{input_update_firmware,input_unpair,update_firmware,reset_to_spl,fwupdate_unlock,write_provisioning_data,fpga_erase_flash,fpga_reprogram} \
    syncboss_internal_input_force_{spl_update,peripheral_spl_update,peripheral_app_update}; do grep -aq "$s" $R/q2/libq2island.so || abort "the preload library does not refuse: $s"; done

{ grep -hE '^[A-Za-z0-9_.-]+=' $R/{system,vendor}/build.prop $R/{system_ext,product,odm}/etc/build.prop
  sed -n 's/^ro\.product\.vendor\./ro.product./p; s/^ro\.vendor\.build\.fingerprint=/ro.build.fingerprint=/p' $R/vendor/build.prop
  sed -nE '/serialno/d; s/^androidboot\.([^ ]+) = "(.*)"$/ro.boot.\1=\2/p' /proc/bootconfig
  # ocal.rgb=0: the tracker does not switch the colour cameras on every 21 s to check their calibration (suspected of the sudden restarts)
  # fw_update_complete: "no update is pending" (Meta's fw_init, which would do one, does not exist here)
  printf '%s\n' ro.hardware=$HW ro.boot.hardware=$HW sys.boot_completed=1 dev.bootcomplete=1 vendor.syncbosshal.fw_update_complete=true \
    persist.vendor.syncbosshal.disable_fw_version_check=false vendor.syncbosshal.wait_for_service=false vendor.syncboss_consumers_ctl_stop=false \
    persist.vendor.ovr.tracking.ocal.rgb=0 log.tag=D persist.log.tag=D q3s.guard=yes; } > $R/q2/props
if [ -n "$Q3" ]; then   # the lens sensor: the first of its two names that answers, by the name it has here. Without one Meta's service ends at once
  N=; for f in /sys/bus/i2c/drivers/as5510/*/adc_raw_value /sys/bus/i2c/drivers/ak09973/*/iio:device*/in_magn_z_raw; do V=$(cat $f 2>/dev/null) && [ -n "$V" ] && { N=$f; break; }; done
  if [ -z "$N" ]; then N=/q2/lenses; V=$(for f in $P/IPD_{MIN,MAX}_ADC; do cat $f; echo; done 2>/dev/null | awk 'NF' | awk '{ s += $1; n++ } END { printf "%d", n ? s / n : 0 }'); echo $V > $R$N; fi
  log "  lens sensor: $N says $V"
  printf '%s\n' ro.iad.sysfs_nodes=$N vendor.syncbosshal.disable_uart_thread=true >> $R/q2/props   # the second as Quest OS sets it on this headset
fi
chmod 666 $R/q2/props
# The answer can only come from the preload library: Android's real property store is not here.
[ "$(tool "$SYSTEM" /system/bin/getprop q3s.guard 2>$O/guard.txt)" = yes ] || abort "the preload library does not work, so updates would not be refused: $(tail -n 3 $O/guard.txt)"
log "  no images, SWD covered, /sys read-only, preload library works"

stdbuf -oL dmesg -W >> $O/dmesg.txt 2>&1 & LOGGERS=$!
python3 $M/q2logd.py $R/dev/socket/logdw $O/logcat.log > $O/logd.txt 2>&1 & LOGGERS="$LOGGERS $!"
sleep .5; for p in $LOGGERS; do kill -0 $p || abort "the logs do not run, so nobody would see an update: $(cat $O/dmesg.txt $O/logd.txt)"; done

log "== the tracking DSP"
if [ -n "$Q3" ]; then for i in {1..60}; do grep -q running $D/state && [ $((SECONDS-DSP)) -ge 2 ] && break; sleep .1; done
else grep -q running $D/state || { echo 1 > /sys/kernel/boot_cdsp/boot; sleep 4; }; fi
log "  $(cat $D/state)"

log "== Meta's programs"
start servicemanager "$SYSTEM" /system/bin/servicemanager
start hwservicemanager "$SYSTEM" /system/bin/hwservicemanager
start wakelocks "$SYSTEM" /system/bin/hw/android.system.suspend-service
start vndservicemanager "$VENDOR" /vendor/bin/vndservicemanager /dev/vndbinder
start cdsprpcd "$VENDOR" /vendor/bin/cdsprpcd
start telemetry "$SYSTEM" /system_ext/bin/hw/vendor.oculus.hardware.telemetry@1.0-service
start allocator "$VENDOR" /vendor/bin/hw/vendor.qti.hardware.display.allocator-service
start sensors "$VENDOR" /odm/bin/hw/vendor.oculus.hardware.sensors@1.0-service
waitlog sensors 40 "sensor HAL ready\|components have been initialized, ready"
start standins "$SYSTEM" /q2/q2islandhost "" ""
start fidelity "$FIDELITY" /system_ext/bin/trackingfidelityservice   # tells the tracker what to track, and with it which cameras run
start tracking "$TRACKER" /odm/bin/trackingservice

controllers() {   # "<left|right> <id>:<serial>:<firmware>:<hardware>" for each connected controller, from the sensors service's log
  awk '/Syncboss input [0-9a-f]+ hardware/{for(i=1;i<=NF;i++) if($i=="input"){k=substr($(i+1),1,8); full[k]=$(i+1); if($NF~/^0x/) hw[k]=$NF}}
    /^ *id +:/{id=substr($NF,1,8)} /^ *serial +:/{sn[id]=$NF} /^ *fw ver +:/{fw[id]=$NF} /^ *handedness +:/{h[id]=$NF}
    END{for(i in h) if(length(full[i])==16) printf "%s %s:%s:%s:%s\n", h[i], full[i], (sn[i]?sn[i]:"unknown"), (fw[i]?fw[i]:"0.0.0"), hw[i]}' $O/sensors.log
}
hands() {   # q2metapose asks which controller is which: Meta's own report says it
  [ -e /run/q2metactl.need ] || return; rm -f /run/q2metactl.need
  tool "$SYSTEM" /system/bin/dumpsys tracking 2>/dev/null | awk '
    /ControllerTrackerHost|ControllerTracker/{c=1} /(^|[^A-Za-z])Right --/{h="Right"} /(^|[^A-Za-z])Left --/{h="Left"}
    h!="" && match($0,/trans=\([^)]*\)/){t=substr($0,RSTART+7,RLENGTH-8); gsub(/,/," ",t); print h, t; h=""}' > /run/q2metactl.tmp && mv /run/q2metactl.tmp /run/q2metactl.hands
}
again() {   # the tracker asks a new controller for its calibration once; one that just woke up has no answer yet and is left out
  [ -n "$told" ] && [ "$told" != "$taken" ] && [ $tries -lt 20 ] && [ $((SECONDS-announced)) -ge 8 ] || return
  local type id rest; announced=$SECONDS; : > $R/q2/ctl-again.tmp
  while IFS=' :' read -r type id rest; do
    grep -aq "Registering primary controller $id" $O/tracking.log || { tries=$((tries+1)); echo "$tries $type" >> $R/q2/ctl-again.tmp; }
  done <<< "$told"
  if [ -s $R/q2/ctl-again.tmp ]; then mv $R/q2/ctl-again.tmp $R/q2/ctl-again; log "a controller is not in the tracker yet, announced again (try $tries)"
  else taken=$told; log "the tracker has all connected controllers"; fi
}
buzz() {   # SteamVR's driver writes into this pipe when a controller should vibrate; q2haptics gives it to Meta's tracker
  [ $MODE = live ] && [ -n "$told" ] && [ $((SECONDS-tried)) -ge 10 ] || return
  [ "$told" = "$buzzing" ] && kill -0 $BUZZ 2>/dev/null && return
  [ -z "$BUZZ" ] || kill $BUZZ 2>/dev/null
  buzzing=$told; tried=$SECONDS
  ( exec env -i $ENVIRONMENT LD_LIBRARY_PATH=$SYSTEM /usr/bin/chroot $R /q2/q2haptics "0$(sed -n 's/^1 \([0-9a-f]*\):.*/\1/p' <<< "$told")" \
    "0$(sed -n 's/^0 \([0-9a-f]*\):.*/\1/p' <<< "$told")" ) <> /dev/shm/q2haptic >> $O/vibration.log 2>&1 & BUZZ=$!
}
if [ $MODE = live ] || [ -n "$Q3" ]; then
  [ -p /dev/shm/q2haptic ] || mkfifo -m 666 /dev/shm/q2haptic
  $M/q2metapose ${PID[tracking]} > /dev/null 2>&1 & LOGGERS="$LOGGERS $!"
  python3 $M/q2ctlinput.py > $O/ctlinput.txt 2>&1 & LOGGERS="$LOGGERS $!"   # only listens
  [ -z "$Q3" ] || { python3 $M/q3hold ${PID[@]} > $O/hold.txt 2>&1 & LOGGERS="$LOGGERS $!"; }
fi
if [ $MODE = live ]; then
  log "== live: the pose goes to /dev/shm/q2pose (state: /var/log/q3s/metapose.txt), buttons to /dev/shm/q2ctl, vibration from /dev/shm/q2haptic. Stop: systemctl stop q3s-meta"
else log "== 75 s: put the headset on or turn it slowly in a lit room, press a button on both controllers and hold them in view"; fi
levels() {   # Quest 3, every 20 s in the PC's log: how each controller is tracked, and where head and controllers are
  [ -n "$Q3" ] && [ $((SECONDS-leveled)) -ge 20 ] || return; leveled=$SECONDS
  tool "$SYSTEM" /system/bin/dumpsys tracking 2>/dev/null | awk '/(^|[^A-Za-z])Right --/{h="right"} /(^|[^A-Za-z])Left --/{h="left"}
    h!="" && match($0,/Tracking Level: [A-Za-z0-9]+/){s=s " " h " " substr($0,RSTART+16,RLENGTH-16); h=""} END{print "q3s-pose: controllers:" s}' > /dev/kmsg
  { tail -n 5 /var/log/q3s/metapose.txt | grep -aE 'newest state|tracked, age'; [ -z "$EYES" ] || tail -n 1 $O/eyes.log; } 2>/dev/null | cut -c1-330 | sed 's/^/q3s-pose: /' | while IFS= read -r l; do echo "$l" > /dev/kmsg; done
}
eyes() {   # Quest 3: the colour cameras run while /run/q3s/eyes.on exists; q3eyes puts their pictures, straightened, into /dev/shm/q3eyes
  [ -n "$Q3" ] && [ -x $R/q2/q3eyes ] || return
  if [ -e /run/q3s/eyes.on ]; then
    [ -n "$EYES" ] && kill -0 $EYES 2>/dev/null && return
    [ -z "$EYES" ] || { EYES=; log "the colour cameras stopped: $(tail -n 2 $O/eyes.log | tr '\n' ' ')"; rm -f /run/q3s/eyes.on; return; }
    python3 $M/q3eyesmap $R/persist/calibration/camera_calibration.json $R/q2/eyes.map 2>> $O/eyes.log || { log "no lens numbers for the colour cameras"; rm -f /run/q3s/eyes.on; return; }
    ( exec env -i $ENVIRONMENT LD_LIBRARY_PATH=$TRACKER /usr/bin/chroot $R /q2/q3eyes ) <> /dev/shm/q3eyes >> $O/eyes.log 2>&1 & EYES=$!
    chmod 644 /dev/shm/q3eyes; log "starting the colour cameras"
    ( sleep 4; grep -a "^q3eyes:" $O/eyes.log | tail -n 24 | cut -c1-300 | while IFS= read -r l; do echo "q3s-pose: $l" > /dev/kmsg; done ) &
  elif [ -n "$EYES" ]; then
    kill $EYES 2>/dev/null; wait $EYES 2>/dev/null; EYES=; log "the colour cameras are off: $(grep 'picture pairs' $O/eyes.log | tail -n 1)"
  fi
}
EYES=; leveled=$SECONDS
T0=$SECONDS; told=""; taken=""; announced=0; tries=0; both=""; dead=" "; buzzing=""; BUZZ=""; tried=-10
while [ $MODE = live ] || [ $((SECONDS-T0)) -lt 75 ]; do
  sleep 1; watchdog; hands; again; buzz; levels; eyes
  for n in "${!PID[@]}"; do alive $n || [[ $dead == *" $n "* ]] || { dead="$dead$n "; log "$n ENDED: $(tail -n 6 $O/$n.log)"; }; done
  [[ $dead == *" sensors "* || $dead == *" tracking "* ]] && break
  if [ -z "$both" ] && [ $((SECONDS % 3)) = 0 ]; then   # each controller is announced to the tracker once it has connected
    c=$(controllers | sed -n 's/^right/0/p; s/^left/1/p' | sort)   # 0 is right on a Quest 3S
    [ -z "$c" ] || [ "$c" = "$told" ] || { echo "$c" > $R/q2/ctl-late.tmp; mv $R/q2/ctl-late.tmp $R/q2/ctl-late; told=$c; announced=$SECONDS
      [ "$(echo "$c" | wc -l)" = 2 ] && both=1; log "controllers connected: $(echo "$c" | sed 's/^0.*/right/; s/^1.*/left/' | tr '\n' ' ')"
      # the preload library cannot compare versions without Meta's update file, so this does
      [ -n "$Q3" ] || ! echo "$c" | grep -vq ':210\.21\.65535:' || log "WARNING: a controller has other firmware than this Quest OS build expects (210.21.65535): update it in Quest OS"; }
  fi
  for s in 30 60; do [ $((SECONDS-T0)) -lt $s ] || [ -d $O/${s}s ] || snapshot ${s}s; done
done
