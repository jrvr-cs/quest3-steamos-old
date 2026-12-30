#!/bin/sh
set -e
up=$(cd "$1" && pwd)
vulkan=$(cd "$2" && pwd)
mkdir -p "$3"
out=$(cd "$3" && pwd)
work=$(mktemp -d)
linux="--target=aarch64-linux-gnu -O2 -mno-outline-atomics -nostdlib -ffreestanding -fno-stack-protector -fuse-ld=lld"
android="--target=aarch64-linux-android30 -O2 -mno-outline-atomics -w -DQ3S -nostdlib -fuse-ld=lld -Wl,-z,max-page-size=4096"
program="-fPIE -pie -Wl,-dynamic-linker,/system/bin/linker64 -Wl,-z,now -Wl,--hash-style=gnu"
island=$up/image/src/island
stubs="-L$island/stub -l:libc.so -l:libdl.so"

clang --target=aarch64-linux-gnu -shared -nostdlib -fuse-ld=lld -Wl,-soname,libc.so.6 -o "$work/libc.so.6" "$up/image/src/hmd/libcstub.c"
clang++ $linux -fPIC -shared -fno-exceptions -fno-rtti -fno-threadsafe-statics -fno-math-errno -fvisibility=hidden -std=c++17 \
	-isystem "$up/image/src/hmd/stub" -I"$up/image/src/hmd" -Wl,--version-script="$up/image/src/hmd/exports.map" \
	-Wl,-z,defs -Wl,-soname,driver_q2hmd.so -o "$out/driver_q2hmd.so" "$up/image/src/hmd/driver_q2hmd.cpp" "$work/libc.so.6"

cp -r "$up/image/src/layer" "$work/layer"
if command -v glslangValidator > /dev/null; then
	(cd "$work/layer" && glslangValidator -V --target-env vulkan1.1 --vn q2warp_spv -o q2warp_spv.h q2warp.comp > /dev/null)
else
	cp "$4" "$work/layer/q2warp_spv.h"
fi
clang --target=aarch64-linux-gnu -shared -nostdlib -fuse-ld=lld -Wl,-soname,libc.so.6 -o "$work/libc.so.6" "$work/layer/libcstub.c"
clang $linux -fPIC -shared -fvisibility=hidden -I"$vulkan/include" -Wl,-z,defs -Wl,-soname,libq2vrdisplay.so -o "$out/libq2vrdisplay.so" "$work/layer/q2vrdisplay.c" "$work/libc.so.6"

clang $android -fPIC -shared -Wl,-soname,libq2island.so -Wl,--hash-style=both -o "$out/libq2island.so" "$island/shim.c" $stubs
clang $android $program -o "$out/q2islandhost" "$up/island_fix_2_10_rev2/v14/host.c" $stubs
clang $android $program -Wl,--build-id -o "$out/q2haptics" "$island/haptics.c" $stubs
clang $linux -static -fno-builtin -fno-math-errno -DQ3S -o "$out/q2metapose" "$island/metapose.c"
rm -r "$work"
python3 -B "$(dirname "$0")/check.py" "$up/image/src/hmd/driver_q2hmd.cpp"
python3 -B "$(dirname "$0")/aimcheck.py" "$up"

grep -q Q2ISLAND-BLOCKED-FW "$out/libq2island.so"
grep -q "syncboss packet" "$out/libq2island.so"
grep -q /run/q2metarecenter "$out/q2metapose"
