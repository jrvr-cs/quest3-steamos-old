import math
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

PITCH, FOCAL, SHIFT, TILT = 2.085e-05, 0.0301937, 144, math.radians(21)
CURVE = [1.0, 1.048, 1.1061, 1.1757, 1.2621, 1.3728, 1.5371, 1.7883, 2.0173, 2.2049, 2.3636]


def curve(square):
    at = 10 * square
    k = min(int(at), 9)
    t, o, a, b = at - k, 1 - (at - k), CURVE[k], CURVE[k + 1]
    first = b - a if k == 0 else (b - CURVE[k - 1]) / 2
    last = b - a if k == 9 else (CURVE[k + 2] - a) / 2
    return (a * (1 + 2 * t) + first * t) * o * o + (b * (1 + 2 * o) - last * o) * t * t


def seen(eye, column, row):
    x = ((4127 - column - (2064 if eye else 0)) + 0.5 - 1032) * PITCH / FOCAL
    y = (2207 - row + 0.5 - 1104) * PITCH / FOCAL
    x -= (-SHIFT if eye else SHIFT) * PITCH / FOCAL
    turn = -TILT if eye else TILT
    x, y = x * math.cos(turn) - y * math.sin(turn), x * math.sin(turn) + y * math.cos(turn)
    square = x * x + y * y
    return None if square >= 0.99 else (x * curve(square), -y * curve(square))


def drawn(raw, view):
    left, right, top, bottom = raw
    x = (2 * view[0] - (right + left)) / (right - left)
    y = (2 * view[1] - (bottom + top)) / (bottom - top)
    return (x + 1) / 2, (1 - y) / 2


def program(source):
    begin = source.index("static const float LA[11]")
    curves = source[begin:source.index("static float crom(")]
    settings = source[source.index("static int QUEST3 = 0;"):source.index("// panel position (eye canvas")]
    warp = source[source.index("static void quest3_distort"):source.index("static int OLDLENS = 0;")]
    raw = re.search(r"void GetProjectionRaw\(EVREye e, .*?\) override\n\t\{(.*?)\n\t\}", source, re.S)[1]
    return f"""#include <math.h>
#include <stdio.h>
#include <stdlib.h>
enum EVREye {{ Eye_Left, Eye_Right }};
static int OLDLENS = 0; static float TPROJ = 1;
static int envi(const char *n, int d) {{ const char *v = getenv(n); return v && *v ? atoi(v) : d; }}
{curves}{settings}{warp}
static void raw(EVREye e, float *l, float *r, float *t, float *b) {{{raw}
}}
int main() {{
	set_ipdpos(2);
	for (int e = 0; e < 2; e++) {{
		float l, r, t, b;
		raw((EVREye)e, &l, &r, &t, &b);
		printf("R %d %.7f %.7f %.7f %.7f\\n", e, l, r, t, b);
		for (int c = 8; c < 2064; c += 64) for (int y = 8; y < 2208; y += 64) {{
			float q[2];
			quest3_distort(e, (c + 0.5f) / 2064, (y + 0.5f) / 2208, q);
			printf("P %d %d %d %.7f %.7f\\n", e, c + (e ? 0 : 2064), y, q[0], q[1]);
		}}
	}}
}}
"""


def main(path):
    with tempfile.TemporaryDirectory() as room:
        Path(room, "t.cpp").write_text(program(Path(path).read_text(encoding="utf-8")))
        subprocess.run(["clang++", "-O1", "-w", "-o", f"{room}/t", f"{room}/t.cpp"], check=True)
        lines = subprocess.run([f"{room}/t"], env={**os.environ, "Q2VR_QUEST3": "1"}, capture_output=True, text=True, check=True).stdout.splitlines()
    raws, worst, points = {}, 0.0, 0
    for line in lines:
        kind, eye, *numbers = line.split()
        if kind == "R":
            raws[int(eye)] = [float(n) for n in numbers]
            continue
        column, row, u, v = int(numbers[0]), int(numbers[1]), float(numbers[2]), float(numbers[3])
        view = seen(int(eye), column, row)
        if view and 0 <= u <= 1 and 0 <= v <= 1:
            want = drawn(raws[int(eye)], view)
            worst, points = max(worst, abs(want[0] - u), abs(want[1] - v)), points + 1
    print(f"SteamVR's picture and the lenses: {points} points, at most {worst:.5f} of the picture apart")
    if points < 1500 or worst > 0.001:
        sys.exit("SteamVR would draw the world in another place than the lenses show it.")


if __name__ == "__main__":
    main(sys.argv[1])
