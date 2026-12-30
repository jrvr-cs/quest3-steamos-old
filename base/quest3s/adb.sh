#!/bin/sh
# /opt/q3s/adb (q3s-adb.service): adb over the USB cable with SteamOS's own adbd.
# net: next to the disk, over the cable's network (tools/q3s_adb.py on the PC). pre, on, off: as a USB device, when the disk is not on that cable.
# Never over Wi-Fi: this adbd asks nobody for a key ("authentication not required", tried on 2026-12-29).
G=/sys/kernel/config/usb_gadget/g1; F=/dev/usb-ffs/adb
bind() { i=0; until ls /sys/class/udc | head -n 1 > $G/UDC; do i=$((i + 1)); [ $i -lt 50 ] || return 1; sleep 0.1; done 2>/dev/null; }   # refused until adbd has said what it is
case "$1" in
net)   # adbd listens on every network: without this rule in both firewalls it must not start
  for t in iptables ip6tables; do
    set -- INPUT -p tcp --dport 5555 ! -i usb0 -j DROP
    $t-legacy -w 5 -C "$@" 2>/dev/null || $t-legacy -w 5 -I "$@" || exit 1
  done ;;
pre)   # without ep0 adbd would listen on the network instead: then it must not start
  mkdir -p $G/functions/ffs.adb $F; [ -e $F/ep0 ] || mount -t functionfs adb $F; [ -e $F/ep0 ] ;;
on)
  echo > $G/UDC
  ln -sfn $G/functions/ffs.adb $G/configs/c.1/ffs.adb
  echo quest3s-steamos > $G/strings/0x409/serialnumber
  echo 0x0106 > $G/idProduct   # another product number, or Windows keeps the drivers from before
  echo 1 > $G/os_desc/use; echo 1 > $G/os_desc/b_vendor_code; echo MSFT100 > $G/os_desc/qw_sign   # Windows then takes its own driver for adb
  [ -e $G/os_desc/c.1 ] || ln -s $G/configs/c.1 $G/os_desc/c.1
  bind ;;
off)   # the serial console and the window on the PC go on without adb
  echo > $G/UDC; rm -f $G/os_desc/c.1 $G/configs/c.1/ffs.adb; echo 0 > $G/os_desc/use; echo 0x0105 > $G/idProduct; bind ;;
esac
