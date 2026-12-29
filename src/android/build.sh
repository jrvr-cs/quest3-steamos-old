#!/bin/sh
set -e
here=$(cd "$(dirname "$0")" && pwd)
source=$1
out=$2
work=$(mktemp -d)
flags="--target=aarch64-linux-android30 -O2 -w -nostdlib -fuse-ld=lld -Wl,-z,max-page-size=4096"
stub() {
	library=$1
	shift
	for name in "$@"; do echo "void $name(void) {}"; done > "$work/$library.c"
	if [ "$library" = libc ]; then sed -i '/ stdout(/d' "$work/libc.c"; echo "void *stdout;" >> "$work/libc.c"; fi
	clang $flags -fno-builtin -fPIC -shared -Wl,-soname,$library.so -o "$work/$library.so" "$work/$library.c"
}
stub libc stdout printf puts putchar strtod poll read exit strcmp memset memcpy setvbuf clock_gettime
stub libm sin fmin
stub libdl dlopen dlsym dlerror
stub liblog __android_log_set_logger __android_log_stderr_logger
clang $flags -U_FORTIFY_SOURCE -fPIE -pie -I"$here/include" -I/usr/include -I/usr/include/x86_64-linux-gnu -Wl,-dynamic-linker,/system/bin/linker64 -Wl,-z,now -Wl,--hash-style=both \
	-o "$out" "$here/start.c" "$source" -L"$work" -lc -lm -ldl -llog
rm -r "$work"
