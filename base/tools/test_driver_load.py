#!/usr/bin/env python3
"""image/prebuilt/driver_q2hmd.so can be loaded: every symbol it needs is one that the C library stub it is linked with
names (all of them are in the headset's libc). A driver with any other one is refused by SteamVR ("undefined symbol") and
there is no headset at all, which a build and an image packed from it do not show."""
import re, struct, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SO = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / 'image/prebuilt/driver_q2hmd.so'

def dynsyms(b):
    """(needed, given) names in the dynamic symbol table of a 64-bit little-endian ELF file."""
    assert b[:6] == b'\x7fELF\x02\x01', 'not a 64-bit ELF file'
    shoff, = struct.unpack_from('<Q', b, 0x28)
    size, count = struct.unpack_from('<HH', b, 0x3a)
    heads = [struct.unpack_from('<IIQQQQIIQQ', b, shoff + i * size) for i in range(count)]
    tab = next(h for h in heads if h[1] == 11)               # SHT_DYNSYM
    text = heads[tab[6]][4]
    need, give = set(), set()
    for at in range(tab[4] + 24, tab[4] + tab[5], 24):
        name, info, _, section = struct.unpack_from('<IBBH', b, at)
        s = b[text + name:b.index(b'\0', text + name)].decode()
        if section: give.add(s)
        elif info >> 4 != 2: need.add(s)                     # a weak one may be missing
    return need, give

need, give = dynsyms(SO.read_bytes())
libc = set(re.findall(r'void (\w+)\(\)', (ROOT / 'image/src/hmd/libcstub.c').read_text()))
assert libc and need, 'nothing to compare'
assert not need - libc, f'{SO.name} needs what the headset does not have: {sorted(need - libc)}'
assert 'HmdDriverFactory' in give, f'{SO.name} has no HmdDriverFactory'
print(f'{SO.name}: all {len(need)} symbols it needs are in libc')
