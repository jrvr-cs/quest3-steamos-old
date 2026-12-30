#!/bin/sh
# q2haptics-run (desk-455) - keeps q2haptics running next to Meta's tracker, in its mount namespace and Android root, for as long as
# that runs.  The tracker's own scripts know nothing of it.  Off: sudo touch /var/lib/q2/novibration and restart.  Log: /run/q2haptics.txt
F=${Q2SHM:-/dev/shm}/q2haptic; RUN=${Q2RUN:-/run/q2island}; R=$RUN/root; IDS=${Q2IDS:-/var/lib/q2/meta_controllers}; PROC=${Q2PROC:-/proc}; H=
[ -p "$F" ] || { rm -f "$F"; mkfifo "$F" || exit 1; }
chmod 666 "$F"; exec 3<>"$F"
trap '[ -n "$H" ] && kill $H 2>/dev/null; exit 0' TERM INT
id() { sed -n "s/^$1  *\([0-9a-fA-F]\{1,16\}\).*/\1/p" "$IDS" 2>/dev/null | head -n 1; }
while :; do
  P=$(cat "$RUN/tracking.pid" 2>/dev/null)
  # desk-456: by its command line: the running tracker renames itself (comm is "binder:5167_7")
  if [ -n "$P" ] && tr '\0' '\n' < "$PROC/$P/cmdline" 2>/dev/null | head -n 1 | grep -q '/trackingservice$'; then
    # the tracker's environment, without the folder with libraries of its own
    E=$(tr '\0' '\n' < "$PROC/$P/environ" | sed 's#:/q2/tracklib:.*##')
    if nsenter -t "$P" -m cp /usr/lib/q2apps/q2haptics "$R/q2/"; then
      echo "$(date +%T) starting (tracker $P)"
      nsenter -t "$P" -m /usr/bin/env -i $E /usr/bin/chroot "$R" /q2/q2haptics "$(id left | grep . || echo 0)" "$(id right | grep . || echo 0)" <&3 & H=$!
      while [ -d "$PROC/$P" ] && kill -0 $H 2>/dev/null; do sleep 2; done
      kill $H 2>/dev/null; wait $H; echo "$(date +%T) ended ($?)"; H=
    fi
  fi
  sleep ${Q2WAIT:-5}
done
