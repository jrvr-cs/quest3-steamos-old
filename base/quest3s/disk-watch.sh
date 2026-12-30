# /run/q3s/q3s-watch (q3s-watch.service): when requests to SteamOS's disk stay unanswered for 10 s, writes to the serial port
# what the headset is doing. Everything it uses is in /run, which is RAM. q3nbd restarts the headset after 90 s.
# It also restarts the headset when it gets too hot: Quest OS has a program for that, the kernel alone stops at 145 degrees.
bb() { /run/q3s/ld-musl-aarch64.so.1 /run/q3s/busybox "$@"; }
# only the ones that move while it hangs are interesting: twice, 4 s apart
count() { bb cat /proc/net/snmp /proc/net/netstat /proc/net/softnet_stat; bb grep -vE ' 0$' /proc/net/snmp6; bb grep usb0 /proc/net/dev; bb cat /proc/net/tcp6; }
counters() { count > /run/q3s/c1; bb sleep 4; count > /run/q3s/c2; echo "-- counters"; bb cat /run/q3s/c1; echo "-- 4 s later"; bb diff /run/q3s/c1 /run/q3s/c2; }
dump() {
  echo "=== q3s-watch: the disk hangs, up $(bb cat /proc/uptime)"
  echo "-- connection"; bb cat /proc/net/tcp6
  echo "-- firewall tables"; bb cat /proc/net/ip6_tables_names /proc/net/ip_tables_names
  echo "-- interfaces"; bb ip addr show usb0; bb cat /proc/net/dev
  counters
  echo "-- messages before the hang"; bb dmesg | bb grep -vE 'q3s-desk|audit|systemd' | bb grep -B 40 'sysrq: Show Blocked' | bb head -n 41
  echo "-- programs"; bb top -b -n 1 | bb head -n 25
  echo "-- kernel"; bb dmesg | bb grep -A 60 'sysrq: Show Blocked' 
  echo "=== end"
}
hot() {   # the limits at which Quest OS shuts down (vendor/etc/thermal_info_config.json): outside, battery, chip
  for z in /sys/class/thermal/thermal_zone*; do
    read -r name < $z/type
    case $name in surf-virt-usr) max=60000;; batt-virt-usr) max=65000;; soc-usr) max=115000;; *) continue;; esac
    read -r temp < $z/temp && [ "$temp" -ge $max ] && return
  done
  return 1
}
empty() {
  read -r state < /sys/class/power_supply/battery/status; read -r left < /sys/class/power_supply/battery/capacity
  [ "$state" = Discharging ] && [ "${left:-100}" -le 2 ]
} 2>/dev/null
end=reboot; bb grep -q q3s_storage=run /proc/cmdline && end=poweroff   # there a restart would only start SteamOS again
n=0; old=; h=0; e=0
while bb sleep 2; do
  if hot; then h=$((h + 1)); else h=0; fi
  [ $h = 3 ] && { echo "q3s-watch: too hot, $name is at $temp: $end" > /dev/kmsg; echo s > /proc/sysrq-trigger; bb sleep 1; bb $end -n -f; }
  if [ $end = poweroff ] && empty; then e=$((e + 1)); else e=0; fi
  [ $e = 5 ] && { echo "q3s-watch: the battery is empty, switching off" > /dev/kmsg; /usr/bin/systemctl poweroff; }
  read -r r _ _ _ w _ _ _ open _ < /sys/block/nbd0/stat
  if [ "$open" != 0 ] && [ "$r $w" = "$old" ]; then n=$((n + 1)); else n=0; fi
  old="$r $w"
  [ $n = 5 ] && { echo w > /proc/sysrq-trigger; dump > /run/q3s/stall.txt 2>&1; }
  [ $n -ge 5 ] && [ $((n % 5)) = 0 ] && bb timeout 8 /run/q3s/ld-musl-aarch64.so.1 /run/q3s/busybox cat /run/q3s/stall.txt > /dev/ttyGS0
done
