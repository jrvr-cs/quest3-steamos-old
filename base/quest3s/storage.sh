#!/bin/sh
# SteamOS on the Quest 3S's own storage. /etc/q3s-storage in the boot image, /opt/q3s/storage in SteamOS.
#   lock        only the partition "userdata" (Quest OS's apps and data) stays writable; with "all" not even that one
#   copy        SteamOS's disk from the PC (/dev/nbd0) goes onto userdata, byte for byte. This ERASES Quest OS's apps and data
#   boot FILE   FILE (pack_ramtest.py --storage run) becomes what the headset starts with. From here and not with fastboot: that
#               takes the slot's "successful" mark away, and after 7 starts without it the bootloader gives the slot up
L() { echo "q3s-storage: $*"; [ ! -t 1 ] || echo "q3s-storage: $*" > /dev/kmsg; }
die() { L "STOPPED: $*"; exit 1; }
part() {   # the name in /dev of the partition $1; there has to be exactly one
  p=$(grep -lx "PARTNAME=$1" /sys/class/block/*/uevent) || die "no partition $1"
  [ $(echo "$p" | wc -l) = 1 ] || die "more than one partition $1"
  p=${p%/uevent}; p=${p##*/}
}
sectors() { cat /sys/class/block/$1/size; }
same() { echo 3 > /proc/sys/vm/drop_caches; cmp -n $3 $1 $2; }   # what is on the storage, not what is still in memory

lock() {
  part userdata; [ $(sectors $p) -ge 67108864 ] || die "userdata is smaller than 32 GB"
  [ "$1" != all ] || p=none
  for d in /sys/class/block/sd*; do
    d=${d##*/}; [ $d = $p ] && continue
    blockdev --setro /dev/$d; [ "$(cat /sys/class/block/$d/ro)" = 1 ] || die "$d is still writable"
  done
  L "$(ls -d /sys/class/block/sd* | wc -l) disks and partitions, writable: $p"
}

copy() {
  part userdata; mb=$(($(sectors nbd0) / 2048)); i=0
  [ $mb -gt 0 ] && [ $(sectors $p) -ge $(sectors nbd0) ] || die "$mb MB do not fit"
  while [ $i -lt $mb ]; do
    dd if=/dev/nbd0 of=/dev/$p bs=1M skip=$i seek=$i count=512 conv=notrunc 2>/dev/null || die "cannot copy at $i MB"
    i=$((i + 512)); L "copied $i of $mb MB"
  done
  sync; L "comparing"
  same /dev/nbd0 /dev/$p $((mb * 1048576)) || die "the copy is not the same"
  L "SteamOS is on the headset"
}

boot() {
  s=$(cat /proc/cmdline /proc/bootconfig 2>/dev/null | grep -o 'androidboot.slot_suffix[ ="]*_[ab]' | tail -n 1); s=${s##*_}
  [ -n "$s" ] || die "which slot is it?"
  part boot_$s; size=$(stat -c %s "$1") || die "no file $1"
  [ "$(head -c 8 "$1")" = 'ANDROID!' ] && [ $((size % 4096)) = 0 ] && [ $size -le $(($(sectors $p) * 512)) ] || die "$1 is no boot image for this partition"
  grep -aq "Linux version $(uname -r) " "$1" && grep -aq q3s_storage=run "$1" || die "$1 does not start this SteamOS"
  old=/var/lib/q3s/boot_$s-before.img; first=/var/lib/q3s/boot_$s-first.img
  dd if=/dev/$p of=$old bs=1M 2>/dev/null && sync && cmp $old /dev/$p || die "cannot save the old one"
  [ -e $first ] || cp $old $first
  blockdev --setrw /dev/$p
  dd if="$1" of=/dev/$p bs=1M conv=notrunc 2>/dev/null; sync
  if same "$1" /dev/$p $size; then r="the headset starts with $1 now"
  else dd if=$old of=/dev/$p bs=1M conv=notrunc 2>/dev/null; sync; same $old /dev/$p $(stat -c %s $old) && r= || r="WRITING FAILED, boot_$s is damaged: do not restart, flash it from a PC"; fi
  blockdev --setro /dev/$p
  [ -n "$r" ] || die "it did not arrive whole, the old one is back"
  L "$r"
}

case "$1" in lock|copy|boot) "$@" ;; *) sed -n '2,6p' "$0"; exit 2 ;; esac
