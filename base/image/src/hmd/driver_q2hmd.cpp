// driver_q2hmd - minimal SteamVR HMD driver for the Quest 2 running SteamOS (first-light test).
// One HMD, fixed head pose, display = the Quest 2 panel (two 1832x1920 eyes), identity distortion for now.
// Built freestanding with clang (no libstdc++); libc symbols resolve from vrserver at load time.
#include <stddef.h>
#include <stdint.h>
#include "openvr_driver.h"

extern "C" {
int strcmp(const char *, const char *);
void *malloc(size_t);
void free(void *);
int snprintf(char *, size_t, const char *, ...);
char *getenv(const char *);
int open(const char *, int, ...);
int close(int);
long read(int, void *, unsigned long);
long write(int, const void *, unsigned long);
int rename(const char *, const char *);
void *mmap(void *, size_t, int, int, int, long);
int ftruncate(int, long);
struct q2ts { long tv_sec, tv_nsec; };
int nanosleep(const q2ts *, q2ts *);
int clock_gettime(int, q2ts *);
typedef unsigned long q2thread;
int pthread_create(q2thread *, const void *, void *(*)(void *), void *);
struct q2sched { int prio; };
int sched_setscheduler(int, int, const q2sched *);
}
void *operator new(size_t n) { return malloc(n); }
void operator delete(void *p) noexcept { free(p); }
void operator delete(void *p, size_t) noexcept { free(p); }
extern "C" void __cxa_pure_virtual() {}

using namespace vr;

static IVRDriverLog *g_log;
static IVRServerDriverHost *g_host;
static IVRProperties *g_props;
static IVRDriverInput *g_input;
static IVRSettings *g_set;

static void Log(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
extern "C" int vsnprintf(char *, size_t, const char *, __builtin_va_list);
static void Log(const char *fmt, ...)
{
	char b[512];
	__builtin_va_list ap; __builtin_va_start(ap, fmt); vsnprintf(b, sizeof b, fmt, ap); __builtin_va_end(ap);
	if (g_log) g_log->Log(b);
}

// Lock shared by the pose thread (real-time) and vrserver's own threads calling GetPose: a waiter sleeps instead of
// spinning on, so the real-time one cannot keep a normal one that holds the lock off its CPU.
struct Lock {
	volatile int *l;
	explicit Lock(volatile int *p) : l(p) { for (int n = 0; __atomic_exchange_n(l, 1, __ATOMIC_ACQUIRE); n++) if (n > 200) { q2ts t = { 0, 20000 }; nanosleep(&t, 0); } }
	~Lock() { __atomic_store_n(l, 0, __ATOMIC_RELEASE); }
};
static volatile int g_poselock;   // head pose state (read_pose, timewarp, turn-rate history, g_mctl) and each controller's pose

static long mono_ns() { q2ts n; clock_gettime(1 /*CLOCK_MONOTONIC*/, &n); return n.tv_sec * 1000000000L + n.tv_nsec; }
static int envi(const char *n, int d) { const char *v = getenv(n); if (!v || !*v) return d; int r = 0; while (*v >= '0' && *v <= '9') r = r * 10 + (*v++ - '0'); return r; }

// The display is the panel as scanned out: 1920 x 3664 portrait, eyes stacked (left eye = rows 0..1831).
// The 270-degree rotation and the lens pre-warp are both done by vrcompositor's distortion mesh (ComputeDistortion),
// with the same lens model as the desktop warp (q2blit / q2gpuwarp): Quest lens curve, edge tangent TMAX.
static uint32_t DW = 1920, DH = 3664;
static const uint32_t EW = 1832, EH = 1920;           // one eye in "eye canvas" coords (x across, y down), as q2blit
static float TMAX = 2.4f, TPROJ = 1.3f, DCTR = 0.0f;  // edge tangent of the lens model, render half-FOV tangent, lens decenter px
static const float LA[11] = {1.0f,1.0374f,1.0810f,1.1330f,1.1970f,1.2754f,1.3771f,1.5133f,1.7018f,1.9732f,2.3f};
static float crom(float t)
{
	if (t < 0) t = 0; if (t > 1) t = 1;
	float f = t * 10.0f; int i = (int)f; if (i > 9) i = 9; float u = f - (float)i;
	float p1 = LA[i], p2 = LA[i + 1];
	float p0 = i > 0 ? LA[i - 1] : 2 * p1 - p2, p3 = i < 9 ? LA[i + 2] : 2 * p2 - p1;
	return 0.5f * ((2 * p1) + (-p0 + p2) * u + (2 * p0 - 5 * p1 + 4 * p2 - p3) * u * u + (-p0 + 3 * p1 - 3 * p2 + p3) * u * u * u);
}
// ---- Meta's Quest 2 lens model, read from the headset's own VR runtime (libvrapiimpl.so, Quest 2 branch of the HMD
// config function @0x1e3f00; method and Quest 1 numbers: nicolas-riera/quest1-steamos docs/quest1-lens.md, credit):
//   Oculus SDK LensConfig CatmullRom10, K = LA[] above (same table), MaxR 1, MetersPerTanAngleAtCenter 0.0389 m,
//   eye panel 1832 x 1920 px = 0.06018 x 0.06307 m (32.85 um pixels), lens 1.25 mm above the eye-panel centre and,
//   per IPD slider position, (63.4 mm - lens distance) / 2 toward the nose: 2.7 / 0.2 / -2.3 mm (LENS_IN).  FOV per
//   position: inner/outer 42/52, 45/49, 45/43 deg; up 48, down 50 deg.  Chromatic: red 0.996-0.007 r2, blue 1.006+0.020 r2.
// desk-431: the lens offsets were 2.6 / 1.1 / -2.0, fitted to that FOV table; at position 2 (the default) each eye's picture
// was 0.9 mm = 1.3 deg off, in opposite directions.  Meta's own numbers, stock firmware 52371960023100150, odm partition:
// ro.iad.iad_center=0.06340085 with FusedPanelIad::getRenderOffsetFromCenter (libiad-utils.so), and the display's
// vendor.display.cac_ipd_adjust_0..2 = 82 / 6 / -70 px, the same distances.
// ---- Quest 3 (Q2VR_QUEST3=1): two 2064 x 2208 panels side by side in one 4128 x 2208 mode, mounted upside down and tilted by about
// 21 degrees toward each other.  Lens numbers: Meta's own for the Quest 3 (/system/etc/xrs-hmdconfig.capnp.bin: LensConfig
// CatmullRom10 with MaxR 1, 0.0301937 m per tangent, 44/55/54/40 degrees up/down/out/in), the same as in the desktop's warp (q2gpuwarp).
static int QUEST3 = 0;
static float Q3_IN = 144.0f, Q3_COS = 1.0f, Q3_SIN = 0.0f, Q3_FPX = 0.0301937f / 2.085e-05f, Q3_UPPX = 0.0f;
static int IPDPOS = 2;
static float T_IN = 1.0f, T_OUT = 1.1504f, T_UP = 1.1106f, T_DN = 1.1918f, LENS_IN = 0.0002f;
static const float LENS_UP = 0.00125f, PITCH = 0.06018085f / 1832.0f, MPT = 0.0389f;
static void set_ipdpos(int p)
{
	IPDPOS = p < 1 ? 1 : p > 3 ? 3 : p;
	static const float tin[3] = { 0.9004f, 1.0f, 1.0f }, tout[3] = { 1.2799f, 1.1504f, 0.9325f }, iad[3] = { 0.058f, 0.063f, 0.068f };
	// desk-433: Q2VR_FOV % of Meta's view (100-130): the edges of the rendered view, a straight black frame when the eye sits close
	// or the picture lags a head turn, move out of sight.  Same number of pixels, so the middle gets that much coarser.
	float k = envi("Q2VR_FOV", 110) / 100.0f; k = k < 1.0f ? 1.0f : k > 1.3f ? 1.3f : k;
	T_IN = tin[IPDPOS - 1] * k; T_OUT = tout[IPDPOS - 1] * k; T_UP = 1.1106f * k; T_DN = 1.1918f * k;
	LENS_IN = (0.06340085f - iad[IPDPOS - 1]) * 0.5f;
	QUEST3 = envi("Q2VR_QUEST3", 0);
	if (QUEST3) {   // thousandths, whole pixels and thousandths of a degree: envi reads whole numbers only
		T_OUT = 1.3764f * k; T_IN = 0.8391f * k; T_UP = 0.9657f * k; T_DN = 1.4281f * k; LENS_IN = 0;
		Q3_IN = (float)envi("Q2VR_Q3_SHIFT", 144); Q3_FPX = (float)envi("Q2VR_Q3_FOCALPX", 1448); Q3_UPPX = (float)envi("Q2VR_Q3_UPPX", 0);
		float a = envi("Q2VR_Q3_TILT", 21000) / 1000.0f * 0.01745329252f, a2 = a * a;
		Q3_SIN = a * (1 - a2 / 6 * (1 - a2 / 20 * (1 - a2 / 42))); Q3_COS = 1 - a2 / 2 * (1 - a2 / 12 * (1 - a2 / 30));
	}
}
static const float Q3_K[11] = { 1.0f, 1.048f, 1.1061f, 1.1757f, 1.2621f, 1.3728f, 1.5371f, 1.7883f, 2.0173f, 2.2049f, 2.3636f };
static float cr10(float rsq)
{
	const float *K = QUEST3 ? Q3_K : LA;
	float f = 10.0f * rsq; int k = (int)f; if (k < 0) k = 0; if (k > 10) k = 10; float t = f - (float)k;
	float p0, m0, p1, m1;
	if (k == 0) { p0 = 1; m0 = K[1] - K[0]; p1 = K[1]; m1 = 0.5f * (K[2] - K[0]); }
	else if (k < 9) { p0 = K[k]; m0 = 0.5f * (K[k + 1] - K[k - 1]); p1 = K[k + 1]; m1 = 0.5f * (K[k + 2] - K[k]); }
	else if (k == 9) { p0 = K[9]; m0 = 0.5f * (K[10] - K[8]); p1 = K[10]; m1 = K[10] - K[9]; }
	else { p0 = K[10]; m0 = K[10] - K[9]; p1 = p0 + m0; m1 = m0; }
	float omt = 1 - t;
	return (p0 * (1 + 2 * t) + m0 * t) * omt * omt + (p1 * (1 + 2 * omt) - m1 * omt) * t * t;
}
// panel position (eye canvas px: x right, y down in the view) -> render UV for each colour (c: 0 red, 1 green, 2 blue)
static void meta_distort(int eye, float cx, float cy, float uv[3][2])
{
	float px = (cx + 0.5f - (float)EW * 0.5f) * PITCH, py = ((float)EH * 0.5f - (cy + 0.5f)) * PITCH;   // metres, y up
	float lx = eye == 0 ? LENS_IN : -LENS_IN;                    // left eye: the nose is to the right (+x)
	float x = (px - lx) / MPT, y = (py - LENS_UP) / MPT, rsq = x * x + y * y, s = cr10(rsq);
	float cs[3] = { 0.996f - 0.007f * rsq, 1.0f, 1.006f + 0.020f * rsq };
	float l = eye == 0 ? -T_OUT : -T_IN, r = eye == 0 ? T_IN : T_OUT;
	for (int c = 0; c < 3; c++) {
		float tx = x * s * cs[c], ty = y * s * cs[c];            // tangents, x right, y up
		uv[c][0] = (tx - l) / (r - l);
		uv[c][1] = (T_UP - ty) / (T_UP + T_DN);               // v = 0 at the top of the eye render
	}
}
// Quest 3: viewport of one eye as scanned out (u right, v down) -> render UV
static void quest3_distort(int eye, float u, float v, float uv[2])
{
	float x = (2064.0f * (0.5f - u) - (eye == 0 ? Q3_IN : -Q3_IN)) / Q3_FPX, y = (2208.0f * (0.5f - v) + Q3_UPPX) / Q3_FPX;   // the half turn is in the signs
	float s = eye == 0 ? Q3_SIN : -Q3_SIN, xt = x * Q3_COS - y * s, yt = x * s + y * Q3_COS;   // x right, y down
	float r = xt * xt + yt * yt; if (r > 1.0f) r = 1.0f;
	float sc = cr10(r), l = eye == 0 ? -T_OUT : -T_IN, rr = eye == 0 ? T_IN : T_OUT;
	uv[0] = (xt * sc - l) / (rr - l); uv[1] = (yt * sc + T_UP) / (T_UP + T_DN);
}
static int OLDLENS = 0;

// viewport (u across the panel = 0..1920, v down the eye's 1832 panel rows) -> render-target UV of that eye
static void distort(int eye, float u, float v, float *ou, float *ov)
{
	float cx = (float)(EW - 1) - v * (float)EW, cy = u * (float)EH;        // undo the 270-degree rotation (as q2blit)
	float cxs = (float)EW * 0.5f + (eye == 0 ? DCTR : -DCTR), cys = (float)EH * 0.5f, rmax = 0.5f * (float)EH;
	float dx = (cx - cxs) / rmax, dy = (cy - cys) / rmax;
	float rs = __builtin_sqrtf(dx * dx + dy * dy);
	float q = rs;
	for (int k = 0; k < 12; k++) q = rs / crom(q);
	float sc = rs > 1e-6f ? q / rs : 1.0f;
	float tx = dx * sc * TMAX, ty = dy * sc * TMAX;                         // view tangents (x right, y down)
	*ou = (tx + TPROJ) / (2 * TPROJ); *ov = (ty + TPROJ) / (2 * TPROJ);
}

static void setStr(PropertyContainerHandle_t c, ETrackedDeviceProperty p, const char *s)
{
	PropertyWrite_t w = {}; w.prop = p; w.writeType = PropertyWrite_Set; w.pvBuffer = (void *)s;
	uint32_t n = 0; while (s[n]) n++; w.unBufferSize = n + 1; w.unTag = k_unStringPropertyTag;
	g_props->WritePropertyBatch(c, &w, 1);
}
template <class T> static void setVal(PropertyContainerHandle_t c, ETrackedDeviceProperty p, T v, PropertyTypeTag_t tag)
{
	PropertyWrite_t w = {}; w.prop = p; w.writeType = PropertyWrite_Set; w.pvBuffer = &v; w.unBufferSize = sizeof v; w.unTag = tag;
	g_props->WritePropertyBatch(c, &w, 1);
}

class Q2Display : public IVRDisplayComponent {
public:
	void GetWindowBounds(int32_t *x, int32_t *y, uint32_t *w, uint32_t *h) override { *x = 0; *y = 0; *w = DW; *h = DH; }
	bool IsDisplayOnDesktop() override { return envi("Q2VR_ONDESKTOP", 0) != 0; }
	bool IsDisplayRealDisplay() override { return true; }
	void GetRecommendedRenderTargetSize(uint32_t *w, uint32_t *h) override
	{
		*w = (uint32_t)envi("Q2VR_RT", 1440);
		*h = OLDLENS ? *w : (uint32_t)((float)*w * (T_UP + T_DN) / (T_IN + T_OUT) + 0.5f) & ~1u;
	}
	void GetEyeOutputViewport(EVREye e, uint32_t *x, uint32_t *y, uint32_t *w, uint32_t *h) override
	{   // Quest 2: left eye on the lower panel half (Q2VR_EYESWAP=1, set by q2vrtest).
		static int sw = envi("Q2VR_EYESWAP", 0);
		if (QUEST3) { *x = ((e == Eye_Left) != (sw != 0)) ? DW / 2 : 0; *y = 0; *w = DW / 2; *h = DH; return; }   // upside down: the left eye is on the right
		*x = 0; *y = ((e == Eye_Left) != (sw != 0)) ? 0 : DH / 2; *w = DW; *h = DH / 2; }
	void GetProjectionRaw(EVREye e, float *l, float *r, float *t, float *b) override
	{
		if (OLDLENS) { *l = -TPROJ; *r = TPROJ; *t = -TPROJ; *b = TPROJ; return; }
		*l = e == Eye_Left ? -T_OUT : -T_IN; *r = e == Eye_Left ? T_IN : T_OUT; *t = -T_UP; *b = T_DN;
		// SteamVR builds its matrix so that "bottom" is the edge that ends up on top (openvr wiki, ComposeProjection; ALVR does the same).
		// The Quest 2's two are nearly equal; the Quest 3's are 44 and 55 degrees, and the other way round the world bends with every move.
		if (QUEST3) { *t = -T_DN; *b = T_UP; }
	}
	DistortionCoordinates_t ComputeDistortion(EVREye e, float u, float v) override
	{
		DistortionCoordinates_t d;
		if (QUEST3) {
			float q[2]; quest3_distort(e == Eye_Left ? 0 : 1, u, v, q);
			d.rfRed[0] = d.rfGreen[0] = d.rfBlue[0] = q[0]; d.rfRed[1] = d.rfGreen[1] = d.rfBlue[1] = q[1]; return d;
		}
		if (OLDLENS) {
			float ou, ov; distort(e == Eye_Left ? 0 : 1, u, v, &ou, &ov);
			d.rfRed[0] = d.rfGreen[0] = d.rfBlue[0] = ou; d.rfRed[1] = d.rfGreen[1] = d.rfBlue[1] = ov; return d;
		}
		float cx = (float)(EW - 1) - v * (float)EW, cy = u * (float)EH;    // undo the 270-degree rotation (as q2blit)
		float uv[3][2]; meta_distort(e == Eye_Left ? 0 : 1, cx, cy, uv);
		d.rfRed[0] = uv[0][0]; d.rfRed[1] = uv[0][1]; d.rfGreen[0] = uv[1][0]; d.rfGreen[1] = uv[1][1];
		d.rfBlue[0] = uv[2][0]; d.rfBlue[1] = uv[2][1];
		return d;
	}
	bool ComputeInverseDistortion(HmdVector2_t *res, EVREye e, uint32_t ch, float u, float v) override
	{ (void)e; (void)ch; (void)res; (void)u; (void)v; return false; }
};

// ---- head rotation from q2headtrack: /dev/shm/q2pose = seq u32 (seqlock), then at +8: qw qx qy qz t wx wy wz (doubles)
static volatile uint32_t *g_pose;
static double g_meta_pos[3], g_meta_vel[3], g_meta_age; static bool g_meta_ok;   // desk-247: position from Meta's tracker (fresh this sample)
// Tracking frame epoch for room calibration: the raw driver frame is the Meta tracker's first good pose put at
// (0, 1.6, 0), or the 3DoF fallback's fixed (0, 1.6, 0).  A new pose source, a restarted Meta stream, or the fallback
// replacing Meta changes the meaning of calibrated room coordinates, so the calibration session token must change too.
static uint32_t g_track_epoch = 1;
static int g_track_source = 0;                 // 0 no pose yet, 1 Meta 6DoF (q2metapose), 2 own 3DoF (q2headtrack)
// desk-251: Meta's controller poses (q2metapose), copied inside the same seqlock: per hand at +256 / +384:
// u32 'MCTL', u32 counter, f64 time, qw qx qy qz, px py pz, vx vy vz, wx wy wz (world)
static double g_mctl[2][14]; static bool g_mctl_ok[2];
static bool read_pose(double o[8])
{
	if (!g_pose) {
		static int tries;
		if (tries++ % 500) return false;               // retry the open about once a second
		int fd = open("/dev/shm/q2pose", 0 /*O_RDONLY*/);
		if (fd < 0) return false;
		void *m = mmap(0, 4096, 1 /*PROT_READ*/, 1 /*MAP_SHARED*/, fd, 0);
		close(fd);
		if (m == (void *)-1) return false;
		g_pose = (volatile uint32_t *)m;
		Log("q2hmd: head tracking pose found (/dev/shm/q2pose)\n");
	}
	// seqlock: the writer (q2headtrack, Python) can sit between its two counter updates for several microseconds, so
	// retry for a while and otherwise reuse the last good pose (desk-115 and earlier returned "no pose" = looking
	// straight ahead for that sample: a flash of a wrongly oriented frame now and then)
	// desk-247: q2metapose (Meta's own tracker) also writes position: +72 px py pz, +96 'META', +104 update time
	static double last[8]; static bool have;
	static bool meta_ctr_have; static uint32_t meta_ctr_last;
	for (int k = 0; k < 20000; k++) {
		uint32_t s0 = __atomic_load_n(g_pose, __ATOMIC_ACQUIRE);
		if (s0 & 1) continue;
		volatile double *d = (volatile double *)((volatile char *)g_pose + 8);
		double t[8], mp[3], mv[3], mt; uint32_t mg, mc;
		for (int i = 0; i < 8; i++) t[i] = d[i];
		for (int i = 0; i < 3; i++) { mp[i] = d[8 + i]; mv[i] = d[13 + i]; }   // +72 position, +112 velocity
		mg = *(volatile uint32_t *)((volatile char *)g_pose + 96); mt = *(volatile double *)((volatile char *)g_pose + 104);
		mc = *(volatile uint32_t *)((volatile char *)g_pose + 100);
		uint32_t cm[2]; double cv[2][14];
		for (int h = 0; h < 2; h++) {
			volatile char *b = (volatile char *)g_pose + 256 + 128 * h;
			cm[h] = *(volatile uint32_t *)b;
			for (int i = 0; i < 14; i++) cv[h][i] = ((volatile double *)(b + 8))[i];
		}
		__atomic_thread_fence(__ATOMIC_ACQUIRE);
		if (__atomic_load_n(g_pose, __ATOMIC_ACQUIRE) == s0) {
			if (!s0) break;
			for (int i = 0; i < 8; i++) o[i] = last[i] = t[i];
			g_meta_ok = false; g_mctl_ok[0] = g_mctl_ok[1] = false;
			bool meta_reset = false;
			if (mg == 0x4154454d) {
				q2ts n; clock_gettime(1 /*CLOCK_MONOTONIC*/, &n);
				double age = (n.tv_sec + n.tv_nsec * 1e-9) - mt;
				if (age > -0.1 && age < 0.3) {
					// q2metapose's update counter (+100) restarts at 1 when the pose bridge restarts, which also puts
					// its first good pose at the raw origin again: a new tracking frame for any calibrated room.
					if (meta_ctr_have && mc < meta_ctr_last) meta_reset = true;
					meta_ctr_last = mc; meta_ctr_have = true;
					for (int i = 0; i < 3; i++) { g_meta_pos[i] = mp[i]; g_meta_vel[i] = mv[i]; } g_meta_age = age; g_meta_ok = true;
					for (int h = 0; h < 2; h++) if (cm[h] == 0x4c54434d) { for (int i = 0; i < 14; i++) g_mctl[h][i] = cv[h][i]; g_mctl_ok[h] = true; }
				}
			}
			if (!g_meta_ok) meta_ctr_have = false;
			if (meta_reset) g_track_epoch++;
			int src = g_meta_ok ? 1 : 2;
			if (src != g_track_source) { g_track_source = src; g_track_epoch++; }
			have = true; return true;
		}
	}
	if (have) { for (int i = 0; i < 8; i++) o[i] = last[i]; return true; }
	return false;
}

// ---- desk-368 timewarp: the display layer (in vrcompositor) re-aims each finished frame at the newest head pose, so it
// must know the pose the frame was rendered with.  With Q2VR_TW=1 the head rotation is held for a whole vblank tick
// (predicted to the tick + Q2VR_PHOTON_MS) and sent with zero angular velocity, so SteamVR renders exactly that, and
// each tick's rotation goes into /dev/shm/q2tw (layout: q2vrdisplay.c, "timewarp step 2"); +24 = the tick whose
// rotation is being served right now.  Q2VR_TWPOSE=0: off.
static volatile uint8_t *g_tw;
static bool tw_map()
{
	if (g_tw) return true;
	static int tries;
	if (tries++ % 500) return false;
	int fd = open("/dev/shm/q2tw", 2 /*O_RDWR*/ | 0100 /*O_CREAT*/ | 02000000 /*O_CLOEXEC*/, 0666);
	if (fd < 0) return false;
	ftruncate(fd, 4096);
	void *m = mmap(0, 4096, 3 /*PROT_READ|PROT_WRITE*/, 1 /*MAP_SHARED*/, fd, 0);
	close(fd);
	if (m == (void *)-1) return false;
	g_tw = (volatile uint8_t *)m;
	Log("q2hmd: timewarp: render pose held per vblank tick (/dev/shm/q2tw)\n");
	return true;
}
// desk-385: angular acceleration of the head, for prediction (idea and numbers from Quest1-SteamOS by nicolas-riera:
// the change of the gyro rate over the last ~10 ms as angular acceleration, capped at 60 rad/s^2, cut the head
// prediction error from 0.106 to 0.060 deg on average there).  Head frame, from the poses read (o[4] time, o[5..7]
// rate); zero until there is a sample 8-50 ms older.  Q2VR_ANGACC: 0 (default) off, 1 sent to SteamVR as the pose's
// angular acceleration (and used by the timewarp prediction), 2 folded into the angular velocity instead.
// Measured on 40 s of real head motion (desk-385), predicting 32 ms ahead at each frame: average error 0.263 -> 0.245 deg,
// but frame-to-frame jumps over 0.5 deg 155 -> 244 (max 3.1 -> 4.3 deg); every window/cap/scale tried was jumpier than
// the angular velocity alone.  Through SteamVR's prediction the estimate adds more noise than it removes - off by default.
// desk-389: how much of the head's turn rate SteamVR predicts with (percent).  Replaying 40 s of real head motion at the
// 32 ms photon time: 100% = lag while turning 0.71 deg, 189 frame-to-frame wobbles over 0.5 deg; 75% = 0.71 deg, 146;
// 50% = 0.89 deg, 93; 0% (Reframed VR's default: no velocity at all) = 1.46 deg, 37.  Default 75 (same accuracy as 100,
// a quarter fewer wobbles).  /var/lib/q2/predict (0-100) changes it live, read twice a second.
static volatile int g_pred_pct = 75;
// Quest 3: Meta's tracker gives a clean turn rate, so all of it is used, and the wearer sets what is left of the delay (/opt/q3s/room,
// "Tune the tracking"): /var/lib/q2/lookahead, -40 to 40 ms, head and controllers
static volatile double g_ahead = 0;
static void ahead_poll()
{
	int fd = open("/var/lib/q2/lookahead", 0), v = 0, sg = 1;
	if (fd >= 0) { char b[8] = { 0 }; long n = read(fd, b, 7); close(fd); const char *s = b; if (n > 0 && *s == '-') { sg = -1; s++; } while (*s >= '0' && *s <= '9') v = v * 10 + (*s++ - '0'); }
	if (v > 40) v = 40;
	double a = sg * v / 1000.0;
	if (a != g_ahead) { Log("q2hmd: poses %d ms further ahead\n", sg * v); g_ahead = a; }
}
static void pred_poll()
{
	int fd = open("/var/lib/q2/predict", 0), v = QUEST3 ? 100 : 75;
	if (QUEST3) ahead_poll();
	if (fd >= 0) { char b[8] = { 0 }; long n = read(fd, b, 7); close(fd); if (n > 0 && b[0] >= '0' && b[0] <= '9') { v = 0; for (int i = 0; i < n && b[i] >= '0' && b[i] <= '9'; i++) v = v * 10 + (b[i] - '0'); } }
	if (v > 100) v = 100;
	if (v != g_pred_pct) { Log("q2hmd: head prediction %d%% of the turn rate\n", v); g_pred_pct = v; }
}
// Which frame the angular velocities go to SteamVR in.  SteamVR turns qRotation by them on the RIGHT (the device's own
// axes); given in world axes, as until desk-433, a turn with the head tilted was predicted about a wrong axis, and the
// picture swam and shook.  Measured with SteamVR on a Quest 1 (Quest1-SteamOS, spin test): 50 ms ahead 4.2 deg average
// error with device axes, 9.2 with world axes; 20 ms 1.1 / 4.0.  /var/lib/q2/hmdvel_local = 0: world axes again (live)
static volatile int g_vel_local = 1;
static void vel_poll()
{
	int fd = open("/var/lib/q2/hmdvel_local", 0), v = 1;
	if (fd >= 0) { char b[4] = { 0 }; if (read(fd, b, 3) > 0) v = b[0] != '0'; close(fd); }
	if (v != g_vel_local) { Log("q2hmd: angular velocities in %s axes\n", v ? "device" : "world"); g_vel_local = v; }
}
static double g_aacc[3];
static int angacc_mode() { static int m = -1; if (m < 0) m = envi("Q2VR_ANGACC", 0); return m; }
static void angacc_note(const double o[8])
{
	static double h[32][4]; static int n, last = -1;
	if (!angacc_mode()) { g_aacc[0] = g_aacc[1] = g_aacc[2] = 0; return; }
	if (last >= 0 && h[last][0] == o[4]) return;                  // same sample as before
	last = (last + 1) % 32; h[last][0] = o[4]; for (int i = 0; i < 3; i++) h[last][1 + i] = o[5 + i]; if (n < 32) n++;
	int best = -1;
	for (int k = 1; k < n; k++) {                                   // newest sample at least 10 ms older
		int j = (last - k + 32) % 32; double dt = o[4] - h[j][0];
		if (dt >= 0.010) { if (dt <= 0.050) best = j; break; }
	}
	if (best < 0) { g_aacc[0] = g_aacc[1] = g_aacc[2] = 0; return; }
	double dt = o[4] - h[best][0], a[3], m = 0;
	for (int i = 0; i < 3; i++) { a[i] = (o[5 + i] - h[best][1 + i]) / dt; m += a[i] * a[i]; }
	m = __builtin_sqrt(m);
	double k = m > 60.0 ? 60.0 / m : 1.0;
	for (int i = 0; i < 3; i++) g_aacc[i] = (a[i] == a[i]) ? a[i] * k : 0;
}
// desk-388: the head's turn rate from its own orientation over the last ~8 ms, instead of the rate q2pose reports.
// On 40 s of real head motion, predicting 32 ms ahead at each frame: average error 0.264 -> 0.184 deg, lag along the
// turn -0.17 -> -0.07 deg, frame-to-frame jumps unchanged (the reported rate differed from the orientation's own by
// ~20 deg/s on average).  Head frame: rotvec(conj(q_old) * q_new) / dt.
// OFF by default: worn, it lagged behind more and doubled on fast left-right shakes.  The replay above scored against
// Meta's own (smoothed) orientation stream, which a smoothed rate naturally matches; the eyes compare against the real
// head, which the reported (gyro) rate follows sooner.  Q2VR_ORIENTRATE=1 or /tmp/q2-orientrate = 1 turns it on.
// Live switch for comparing: /tmp/q2-orientrate containing 0 = the reported rate, 1 = this (read about once a second).
// Several threads call GetPose (our 500 Hz pose loop, and vrserver): only one at a time updates the history.
static volatile int g_or_busy; static volatile long g_or_calls, g_or_skips; static double g_or_diff; static long g_or_ndiff;
static void orient_rate(double o[8])
{
	static double h[64][5]; static int n, last = -1, on = -1; static double tchk;
	if (on < 0) on = envi("Q2VR_ORIENTRATE", 0);
	if (o[4] - tchk > 1.0 || o[4] < tchk) {
		tchk = o[4];
		int fd = open("/tmp/q2-orientrate", 0);
		if (fd >= 0) { char b[4] = { 0 }; if (read(fd, b, 3) > 0) { int v = b[0] == '0' ? 0 : 1; if (v != on) Log("q2hmd: head turn rate from %s\n", v ? "the orientation" : "q2pose (reported)"); on = v; } close(fd); }
	}
	__atomic_add_fetch(&g_or_calls, 1, __ATOMIC_RELAXED);
	if (!on) return;
	if (__atomic_exchange_n(&g_or_busy, 1, __ATOMIC_ACQUIRE)) { __atomic_add_fetch(&g_or_skips, 1, __ATOMIC_RELAXED); return; }   // another thread is in here
	double rep0 = o[5], rep1 = o[6], rep2 = o[7];
	if (last < 0 || h[last][0] != o[4]) { last = (last + 1) % 64; h[last][0] = o[4]; for (int i = 0; i < 4; i++) h[last][1 + i] = o[i]; if (n < 64) n++; }
	int j = -1;
	for (int k = 1; k < n; k++) { int c = (last - k + 64) % 64; double dt = o[4] - h[c][0]; if (dt >= 0.008) { if (dt <= 0.030) j = c; break; } }
	if (j < 0) { __atomic_store_n(&g_or_busy, 0, __ATOMIC_RELEASE); return; }   // no sample 8-30 ms back: keep the reported rate
	const double *a = &h[j][1]; double dt = o[4] - h[j][0];
	// r = conj(a) * o
	double rw = a[0] * o[0] + a[1] * o[1] + a[2] * o[2] + a[3] * o[3];
	double rx = a[0] * o[1] - a[1] * o[0] - a[2] * o[3] + a[3] * o[2];
	double ry = a[0] * o[2] + a[1] * o[3] - a[2] * o[0] - a[3] * o[1];
	double rz = a[0] * o[3] - a[1] * o[2] + a[2] * o[1] - a[3] * o[0];
	if (rw < 0) { rw = -rw; rx = -rx; ry = -ry; rz = -rz; }
	double sn = __builtin_sqrt(rx * rx + ry * ry + rz * rz);
	if (sn < 1e-12) { o[5] = o[6] = o[7] = 0; __atomic_store_n(&g_or_busy, 0, __ATOMIC_RELEASE); return; }
	double x2 = sn * sn;   // half angle = asin(sn) (sn <= ~0.45 here), series - no libm in this freestanding build
	double ang = 2 * sn * (1 + x2 * (1.0 / 6 + x2 * (3.0 / 40 + x2 * (5.0 / 112)))), k = ang / sn / dt;
	double wx = rx * k, wy = ry * k, wz = rz * k;
	if (wx == wx && wy == wy && wz == wz && wx * wx + wy * wy + wz * wz < 900.0) { o[5] = wx; o[6] = wy; o[7] = wz; }   // sane (< ~1700 deg/s)
	double dx = o[5] - rep0, dy = o[6] - rep1, dz = o[7] - rep2;
	g_or_diff += __builtin_sqrt(dx * dx + dy * dy + dz * dz); g_or_ndiff++;
	static double tlog;
	if (o[4] - tlog > 10.0 || o[4] < tlog) {
		if (tlog > 0) Log("q2hmd: orientation rate: %ld GetPose calls in 10 s (%ld while another thread was in), differs from the reported rate by %.1f deg/s on average\n",
		                  g_or_calls, g_or_skips, g_or_ndiff ? g_or_diff / g_or_ndiff * 57.29578 : 0.0);
		tlog = o[4]; g_or_calls = g_or_skips = 0; g_or_diff = 0; g_or_ndiff = 0;
	}
	__atomic_store_n(&g_or_busy, 0, __ATOMIC_RELEASE);
}
// head rotation o[0..3] as of o[4] (s), turning at o[5..7] (rad/s, head frame), carried on to time t (s); as the layer does it
static void tw_predict(const double o[8], double t, double q[4])
{
	double dt = t - o[4]; if (!(dt > 0)) dt = 0; if (dt > 0.08) dt = 0.08;
	double a[3] = { o[5] * dt + 0.5 * g_aacc[0] * dt * dt, o[6] * dt + 0.5 * g_aacc[1] * dt * dt, o[7] * dt + 0.5 * g_aacc[2] * dt * dt },
	       aa = a[0] * a[0] + a[1] * a[1] + a[2] * a[2];
	double d[4] = { 1 - aa / 8, a[0] / 2, a[1] / 2, a[2] / 2 };
	q[0] = o[0] * d[0] - o[1] * d[1] - o[2] * d[2] - o[3] * d[3];
	q[1] = o[0] * d[1] + o[1] * d[0] + o[2] * d[3] - o[3] * d[2];
	q[2] = o[0] * d[2] - o[1] * d[3] + o[2] * d[0] + o[3] * d[1];
	q[3] = o[0] * d[3] + o[1] * d[2] - o[2] * d[1] + o[3] * d[0];
	double n = __builtin_sqrt(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3]);
	if (n > 0) for (int i = 0; i < 4; i++) q[i] /= n;
}
// the rotation to send now: the one held for the layer's current tick (computed on the first call in the tick)
// Quest 3: the head's place is guessed for the same moment as its direction, and SteamVR adds nothing to either (it used to carry the place on
// by itself, for a moment 11 ms later than the one the layer turns the picture to).  g_place: place for the tick held now.
static double g_place[3], g_place_q[4], g_place_t; static bool g_place_ok;
// How good the guesses were, every 10 s in /dev/shm/q3lag: each one against where the head was then
static void guess_check(const double o[8])
{
	struct S { double t, p[3], q[4]; }; static S h[64], g[16]; static int hn, gn, gd; static double sp, mp, sr, mr, sv, vm, tl, last; static int n, ns;
	if (!g_meta_ok || o[4] == last) return;
	last = o[4]; S &s = h[hn++ % 64]; s.t = o[4]; for (int i = 0; i < 3; i++) s.p[i] = g_meta_pos[i]; for (int i = 0; i < 4; i++) s.q[i] = o[i];
	double v = __builtin_sqrt(g_meta_vel[0] * g_meta_vel[0] + g_meta_vel[1] * g_meta_vel[1] + g_meta_vel[2] * g_meta_vel[2]); if (v > vm) vm = v;
	if (hn > 8) { const S &b = h[(hn - 6) % 64]; double dt = s.t - b.t; if (dt > 0.005 && dt < 0.05) { double e = 0; for (int i = 0; i < 3; i++) { double d = (s.p[i] - b.p[i]) / dt - g_meta_vel[i]; e += d * d; } sv += __builtin_sqrt(e); ns++; } }
	if (g_place_ok && (!gn || g[(gn - 1) % 16].t != g_place_t)) { S &a = g[gn++ % 16]; a.t = g_place_t; for (int i = 0; i < 3; i++) a.p[i] = g_place[i]; for (int i = 0; i < 4; i++) a.q[i] = g_place_q[i]; }
	if (gn - gd > 15) gd = gn - 15;
	while (gd < gn && g[gd % 16].t <= o[4]) {
		const S &a = g[gd++ % 16]; double e = 0, c = 0;
		if (o[4] - a.t > 0.01) continue;
		for (int i = 0; i < 3; i++) { double d = a.p[i] - s.p[i]; e += d * d; } e = __builtin_sqrt(e) * 1000;
		for (int i = 0; i < 4; i++) c += a.q[i] * s.q[i]; c = 1 - c * c; double r = c > 0 ? 2 * __builtin_sqrt(c) * 57.29578 : 0;
		sp += e; if (e > mp) mp = e; sr += r; if (r > mr) mr = r; n++;
	}
	if (tl == 0) tl = o[4];
	if (o[4] - tl < 10 || n < 100) return;
	char b[300]; int m = snprintf(b, sizeof b, "SteamVR's pictures were drawn for a head %.1f mm (at most %.0f) and %.2f degrees (at most %.1f) from where it was, before the late aiming; fastest %.2f m/s; the tracker's speed is %.3f m/s from the real one\n",
		sp / n, mp, sr / n, mr, vm, ns ? sv / ns : 0.0);
	int fd = open("/dev/shm/q3lag", 01 | 0100 | 01000 | 02000000, 0644); if (fd >= 0) { if (m > 0) write(fd, b, m < (int)sizeof b ? m : (int)sizeof b - 1); close(fd); }
	sp = mp = sr = mr = sv = vm = 0; n = ns = 0; tl = o[4];
}
static bool tw_held(const double o[8], double q[4])
{
	static int on = -1, photon; static uint64_t held = ~0ull; static double hq[4];
	if (on < 0) { on = envi("Q2VR_TW", 0) == 1 && envi("Q2VR_TWPOSE", 1); photon = envi("Q2VR_PHOTON_MS", 16); }
	if (!on || !tw_map()) return false;
	uint64_t tick = __atomic_load_n((volatile uint64_t *)(g_tw + 8), __ATOMIC_ACQUIRE), tns = *(volatile uint64_t *)(g_tw + 16);
	q2ts n; clock_gettime(1 /*CLOCK_MONOTONIC*/, &n);
	uint64_t now = (uint64_t)n.tv_sec * 1000000000ull + (uint64_t)n.tv_nsec;
	if (!tick || !tns || now < tns || now - tns > 200000000ull) return false;   // no layer ticking: SteamVR predicts as before
	if (tick != held) {
		double at = photon * 1e-3;
		if (QUEST3) {
			double m = *(volatile double *)(g_tw + 32); at = (m > 0.015 && m < 0.06 ? m : 0.026) + g_ahead;
			double dt = tns * 1e-9 + at - o[4]; dt = dt > 0 ? dt < 0.08 ? dt : 0.08 : 0;
			g_place_ok = g_meta_ok; g_place_t = tns * 1e-9 + at;
			for (int i = 0; i < 3; i++) { double v = g_meta_vel[i]; g_place[i] = g_meta_pos[i] + (v == v && v > -20 && v < 20 ? v * dt : 0); }
		}
		tw_predict(o, tns * 1e-9 + at, hq);
		if (QUEST3) for (int i = 0; i < 4; i++) g_place_q[i] = hq[i];
		volatile uint8_t *s = g_tw + 64 + 64 * (tick % 32);
		volatile uint64_t *sq = (volatile uint64_t *)s;
		uint64_t s0 = *sq;
		__atomic_store_n(sq, s0 | 1, __ATOMIC_RELEASE); __atomic_thread_fence(__ATOMIC_SEQ_CST);
		*(volatile uint64_t *)(s + 8) = tick;
		for (int i = 0; i < 4; i++) ((volatile double *)(s + 16))[i] = hq[i];
		if (QUEST3) for (int i = 0; i < 3; i++) ((volatile float *)(s + 48))[i] = (float)g_place[i];   // for /opt/q3s/check
		__atomic_store_n(sq, (s0 | 1) + 1, __ATOMIC_RELEASE);
		__atomic_store_n((volatile uint64_t *)(g_tw + 24), tick, __ATOMIC_RELEASE);   // the tick whose rotation we serve now
		held = tick;
	}
	for (int i = 0; i < 4; i++) q[i] = hq[i];
	return true;
}

// ---- mouse/keyboard pointer from q2input: /dev/shm/q2ptr = seq u32, then at +8: yaw pitch (rad), buttons, stick x, stick y
static volatile uint32_t *g_ptr;
static bool read_ptr(double o[5])
{
	if (!g_ptr) {
		static int tries;
		if (tries++ % 500) return false;
		int fd = open("/dev/shm/q2ptr", 0);
		if (fd < 0) return false;
		void *m = mmap(0, 4096, 1, 1, fd, 0);
		close(fd);
		if (m == (void *)-1) return false;
		g_ptr = (volatile uint32_t *)m;
		Log("q2hmd: mouse/keyboard pointer found (/dev/shm/q2ptr)\n");
	}
	for (int k = 0; k < 20000; k++) {
		uint32_t s0 = __atomic_load_n(g_ptr, __ATOMIC_ACQUIRE);
		if (s0 & 1) continue;
		volatile double *d = (volatile double *)((volatile char *)g_ptr + 8);
		for (int i = 0; i < 5; i++) o[i] = d[i];
		__atomic_thread_fence(__ATOMIC_ACQUIRE);
		if (__atomic_load_n(g_ptr, __ATOMIC_ACQUIRE) == s0) return s0 != 0;
	}
	return false;
}
static void qmul(const double a[4], const double b[4], double o[4])
{
	o[0] = a[0]*b[0] - a[1]*b[1] - a[2]*b[2] - a[3]*b[3]; o[1] = a[0]*b[1] + a[1]*b[0] + a[2]*b[3] - a[3]*b[2];
	o[2] = a[0]*b[2] - a[1]*b[3] + a[2]*b[0] + a[3]*b[1]; o[3] = a[0]*b[3] + a[1]*b[2] - a[2]*b[1] + a[3]*b[0];
}
static void qrot(const double q[4], const double v[3], double o[3])
{
	double x = q[1], y = q[2], z = q[3], w = q[0];
	double tx = 2 * (y * v[2] - z * v[1]), ty = 2 * (z * v[0] - x * v[2]), tz = 2 * (x * v[1] - y * v[0]);
	o[0] = v[0] + w * tx + (y * tz - z * ty); o[1] = v[1] + w * ty + (z * tx - x * tz); o[2] = v[2] + w * tz + (x * ty - y * tx);
}
static double q_sin(double x) { double x2 = x * x; return x * (1 - x2 / 6 * (1 - x2 / 20 * (1 - x2 / 42 * (1 - x2 / 72)))); }
static double q_cos(double x) { double x2 = x * x; return 1 - x2 / 2 * (1 - x2 / 12 * (1 - x2 / 30 * (1 - x2 / 56))); }

// ---- Touch controllers (desk-114) --------------------------------------------------------------------------------------
// q2headtrack decodes the controllers from SyncBoss and publishes /dev/shm/q2ctl: seq u32 (seqlock), then per hand
// (left at +8, right at +136) 16 doubles: counter, aim quaternion w x y z (world), angular velocity xyz (world, rad/s),
// trigger, grip, stick x, stick y, buttons (bit0 A/X, bit1 B/Y, bit2 stick, bit3 menu/Oculus), touch bits, battery %.
// Each hand is one SteamVR controller of the type Steam's dashboard has bindings for (q2vrtest picks it and lists its
// input components in Q2VR_CTLCOMP as "path=source;..."), drawn with the Quest render models.  The right hand falls
// back to the mouse/keyboard pointer (q2input, /dev/shm/q2ptr) while the real right controller sends nothing.
// Pose (as in nicolas-riera/quest1-steamos, controllers.cpp, used with the author's permission): position from an arm
// model (elbow 17 cm beside, 45 cm below, 5 cm in front of the head, turning with its heading; 30 cm forearm along the
// aim); SteamVR's device frame is the Oculus "raw" frame, raw = aim * rotX(60) * inverse(openxr_grip of the model).
static volatile uint32_t *g_ctl;
static bool read_ctl(int slot, double o[16])
{
	if (!g_ctl) {
		static int tries;
		if (tries++ % 500) return false;
		int fd = open("/dev/shm/q2ctl", 0);
		if (fd < 0) return false;
		void *m = mmap(0, 4096, 1, 1, fd, 0);
		close(fd);
		if (m == (void *)-1) return false;
		g_ctl = (volatile uint32_t *)m;
		Log("q2hmd: controller data found (/dev/shm/q2ctl)\n");
	}
	static double last[2][16]; static bool have[2];
	for (int k = 0; k < 20000; k++) {
		uint32_t s0 = __atomic_load_n(g_ctl, __ATOMIC_ACQUIRE);
		if (s0 & 1) continue;
		volatile double *d = (volatile double *)((volatile char *)g_ctl + 8 + slot * 128);
		double t[16];
		for (int i = 0; i < 16; i++) t[i] = d[i];
		__atomic_thread_fence(__ATOMIC_ACQUIRE);
		if (__atomic_load_n(g_ctl, __ATOMIC_ACQUIRE) == s0) {
			if (t[0] <= 0) { have[slot] = false; return false; }      // slot cleared: the hand is gone (not a failed read)
			for (int i = 0; i < 16; i++) o[i] = last[slot][i] = t[i];
			have[slot] = true; return true;
		}
	}
	if (have[slot]) { for (int i = 0; i < 16; i++) o[i] = last[slot][i]; return true; }   // same data: counts as stale
	return false;
}
// desk-216: controller POSITION from the tracking cameras (q2ctltrack): /dev/shm/q2ctlpos = seq u32 (seqlock),
// u32 version, then per hand (left +8, right +72) f64 count, x, y, z (metres, headset frame: x right, y up, z back),
// dots, cameras.  Used while it keeps updating; otherwise the arm model below takes over again.
static volatile uint32_t *g_cpos;
static bool read_ctlpos(int slot, double p[3], double *count)
{
	if (!g_cpos) {
		static int tries;
		if (tries++ % 500) return false;
		int fd = open("/dev/shm/q2ctlpos", 0);
		if (fd < 0) return false;
		void *m = mmap(0, 4096, 1, 1, fd, 0);
		close(fd);
		if (m == (void *)-1) return false;
		g_cpos = (volatile uint32_t *)m;
		Log("q2hmd: camera controller positions found (/dev/shm/q2ctlpos)\n");
	}
	for (int k = 0; k < 20000; k++) {
		uint32_t s0 = __atomic_load_n(g_cpos, __ATOMIC_ACQUIRE);
		if (s0 & 1) continue;
		volatile double *d = (volatile double *)((volatile char *)g_cpos + 8 + slot * 64);
		double c = d[0], x = d[1], y = d[2], z = d[3];
		__atomic_thread_fence(__ATOMIC_ACQUIRE);
		if (__atomic_load_n(g_cpos, __ATOMIC_ACQUIRE) == s0) { *count = c; p[0] = x; p[1] = y; p[2] = z; return c > 0; }
	}
	return false;
}
// desk-220 (q2ctltrack v2): per hand at +256 + 64*h: count, qw qx qy qz = rotation LED-model frame -> headset frame;
// at +512 + 128*h: IMU axis index (-1 = not learned yet), A[9] (v_model = A v_imu)
static bool read_ctlrot(int slot, double q[4], double A[9], int *axis)
{
	if (!g_cpos) return false;
	for (int k = 0; k < 20000; k++) {
		uint32_t s0 = __atomic_load_n(g_cpos, __ATOMIC_ACQUIRE);
		if (s0 & 1) continue;
		uint32_t ver = g_cpos[1];
		volatile double *d = (volatile double *)((volatile char *)g_cpos + 256 + slot * 64);
		volatile double *a = (volatile double *)((volatile char *)g_cpos + 512 + slot * 128);
		double c = d[0], t[4] = { d[1], d[2], d[3], d[4] }, ax = a[0], m[9]; for (int i = 0; i < 9; i++) m[i] = a[1 + i];
		__atomic_thread_fence(__ATOMIC_ACQUIRE);
		if (__atomic_load_n(g_cpos, __ATOMIC_ACQUIRE) != s0) continue;
		if (ver < 2 || c <= 0) return false;
		for (int i = 0; i < 4; i++) q[i] = t[i]; for (int i = 0; i < 9; i++) A[i] = m[i]; *axis = (int)ax;
		return true;
	}
	return false;
}
// desk-222 (q2ctltrack v3): at +768 + 64*h: count, position relative to the head (world axes), rotation (world), valid
static bool read_ctlworld(int slot, double p[3], double q[4])
{
	if (!g_cpos) return false;
	for (int k = 0; k < 20000; k++) {
		uint32_t s0 = __atomic_load_n(g_cpos, __ATOMIC_ACQUIRE);
		if (s0 & 1) continue;
		uint32_t ver = g_cpos[1];
		volatile double *d = (volatile double *)((volatile char *)g_cpos + 768 + slot * 64);
		double v[9]; for (int i = 0; i < 9; i++) v[i] = d[i];
		__atomic_thread_fence(__ATOMIC_ACQUIRE);
		if (__atomic_load_n(g_cpos, __ATOMIC_ACQUIRE) != s0) continue;
		if (ver < 3 || v[0] <= 0 || v[8] < 0.5) return false;
		for (int i = 0; i < 3; i++) p[i] = v[1 + i]; for (int i = 0; i < 4; i++) q[i] = v[4 + i];
		return true;
	}
	return false;
}
// q2headtrack (desk-220): at 2048 + 128*slot of /dev/shm/q2ctl: counter, IMU-frame up, IMU-frame orientation (world)
static bool read_ctlbody(int slot, double q[4])
{
	if (!g_ctl) return false;
	for (int k = 0; k < 20000; k++) {
		uint32_t s0 = __atomic_load_n(g_ctl, __ATOMIC_ACQUIRE);
		if (s0 & 1) continue;
		volatile double *d = (volatile double *)((volatile char *)g_ctl + 2048 + slot * 128);
		double c = d[0], t[4] = { d[4], d[5], d[6], d[7] };
		__atomic_thread_fence(__ATOMIC_ACQUIRE);
		if (__atomic_load_n(g_ctl, __ATOMIC_ACQUIRE) != s0) continue;
		if (c <= 0 || t[0] * t[0] + t[1] * t[1] + t[2] * t[2] + t[3] * t[3] < 0.5) return false;
		for (int i = 0; i < 4; i++) q[i] = t[i];
		return true;
	}
	return false;
}
static void m2q(const double R[9], double q[4])
{
	double tr = R[0] + R[4] + R[8];
	if (tr > 0) { double s = __builtin_sqrt(tr + 1) * 2; q[0] = s / 4; q[1] = (R[7] - R[5]) / s; q[2] = (R[2] - R[6]) / s; q[3] = (R[3] - R[1]) / s; }
	else if (R[0] > R[4] && R[0] > R[8]) { double s = __builtin_sqrt(1 + R[0] - R[4] - R[8]) * 2; q[0] = (R[7] - R[5]) / s; q[1] = s / 4; q[2] = (R[1] + R[3]) / s; q[3] = (R[2] + R[6]) / s; }
	else if (R[4] > R[8]) { double s = __builtin_sqrt(1 + R[4] - R[0] - R[8]) * 2; q[0] = (R[2] - R[6]) / s; q[1] = (R[1] + R[3]) / s; q[2] = s / 4; q[3] = (R[5] + R[7]) / s; }
	else { double s = __builtin_sqrt(1 + R[8] - R[0] - R[4]) * 2; q[0] = (R[3] - R[1]) / s; q[1] = (R[2] + R[6]) / s; q[2] = (R[5] + R[7]) / s; q[3] = s / 4; }
}
static void qnorm4(double q[4]) { double n = __builtin_sqrt(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3]); if (n < 1e-12) { q[0] = 1; q[1] = q[2] = q[3] = 0; return; } for (int i = 0; i < 4; i++) q[i] /= n; }
// a += k * (b - a) on the short arc, normalised (nlerp)
static void qblend(double a[4], const double b[4], double k)
{
	double d = a[0] * b[0] + a[1] * b[1] + a[2] * b[2] + a[3] * b[3], s = d < 0 ? -1 : 1;
	for (int i = 0; i < 4; i++) a[i] += k * (s * b[i] - a[i]);
	qnorm4(a);
}
static void q_yaw(const double q[4], double o[4])        // heading of q (rotation about +y)
{
	double f[3]; const double fw[3] = { 0, 0, -1 }; qrot(q, fw, f);
	double n = __builtin_sqrt(f[0] * f[0] + f[2] * f[2]);
	if (n < 1e-9) { o[0] = 1; o[1] = o[2] = o[3] = 0; return; }
	double c = -f[2] / n, s = -f[0] / n;                  // cos, sin of the yaw angle
	double ch = __builtin_sqrt((1 + c) / 2 > 0 ? (1 + c) / 2 : 0), sh;
	if (ch > 0.1) sh = s / (2 * ch);
	else { sh = __builtin_sqrt((1 - c) / 2 > 0 ? (1 - c) / 2 : 0); if (s < 0) sh = -sh; }
	o[0] = ch; o[1] = 0; o[2] = sh; o[3] = 0;
}
struct CtlIn { double trig, grip, sx, sy; uint32_t btn, touch; };
static float ctl_val(const char *c, const CtlIn &d, bool *scalar)
{
	*scalar = false;
	auto is = [&](const char *s) { return !strcmp(c, s); };
	float sm = (float)(d.sx * d.sx + d.sy * d.sy);
	if (is("ac") || is("av")) return d.btn & 1;
	if (is("at")) return (d.touch & 1) || (d.btn & 1);
	if (is("bc") || is("bv")) return (d.btn >> 1) & 1;
	if (is("bt")) return (d.touch & 2) || (d.btn & 2);
	if (is("sysc") || is("syst") || is("sysv")) return (d.btn >> 3) & 1;
	if (is("mn")) return (d.btn >> 4) & 1;             // left Menu, for games
	if (is("tv")) { *scalar = true; return (float)d.trig; }
	if (is("tc")) return d.trig > 0.7;
	if (is("tt")) return (d.touch & 8) || d.trig > 0.05;
	if (is("gv")) { *scalar = true; return (float)d.grip; }
	if (is("gc")) return d.grip > 0.7;
	if (is("gt")) return d.grip > 0.05;
	if (is("sx")) { *scalar = true; return (float)d.sx; }
	if (is("sy")) { *scalar = true; return (float)d.sy; }
	if (is("kc")) return (d.btn >> 2) & 1;
	if (is("kt")) return (d.touch & 4) || (d.btn & 4) || sm > 0.0025f;
	if (is("rt")) return (d.touch >> 4) & 1;
	return 0;
}
static const char *k_defcomp = "/input/system/click=sysc;/input/a/click=ac;/input/a/touch=at;/input/b/click=bc;/input/b/touch=bt;"
	"/input/x/click=ac;/input/x/touch=at;/input/y/click=bc;/input/y/touch=bt;/input/trigger/value=tv;/input/trigger/touch=tt;"
	"/input/grip/value=gv;/input/grip/touch=gt;/input/joystick/x=sx;/input/joystick/y=sy;/input/joystick/click=kc;"
	"/input/joystick/touch=kt;/input/thumbrest/touch=rt";
static bool g_sysmirror;
// desk-442: a PC's SteamVR is on the picture (q2pcvr makes the file).  Left Menu = the PC's menu, right Oculus = the headset's own:
// SteamVR would open its own for both and pass both on to the PC, so it gets neither (q2vrdash reads them itself)
static bool pcstream()
{
	static int n; static bool on;
	if (n++ % 200 == 0) { int fd = open("/dev/shm/q2pcvr.on", 0); if (fd >= 0) close(fd); on = fd >= 0; }   // about 5 times a second
	return on;
}
// An Android game is running: the left Menu button is the game's (as on Meta's system), the right Oculus one opens the menu
static bool apkgame()
{
	static int n; static bool on;
	if (n++ % 400 == 0) { int fd = open("/sys/fs/cgroup/system.slice/q2-apk-game.service", 0); if (fd >= 0) close(fd); on = fd >= 0; }
	return on;
}
static double g_rightsys;                                 // right menu/Oculus state, mirrored to the left (oculus_touch)
class Q2Ctl : public ITrackedDeviceServerDriver {
public:
	explicit Q2Ctl(int s) : slot(s) {}
	int slot;                                              // 0 left, 1 right
	double camcnt = -1, campos[3] = { 0, 0, 0 }, camw = 0; int camstale = 100000; bool camuse = false; int camdbg = 0, camrej = 0;   // desk-216/219
	double fpos[3] = { 0, 0, 0 }, fvel[3] = { 0, 0, 0 }; bool fvalid = false; int sincecam = 100000; unsigned nsnap = 0;   // desk-222 filter
	// desk-220 orientation: IMU (model frame via the learned axes) with its heading corrected by the cameras
	double yawc[4] = { 1, 0, 0, 0 }; bool yawset = false; double visq[4] = { 1, 0, 0, 0 }; double visrot = -1; int visstale = 100000;
	int rotmode = -1; unsigned nyaw = 0, ntiltrej = 0; double tiltsum = 0;
	// desk-221: last good reads, held for a moment (a single failed read no longer flips the orientation source)
	double lastA[9] = { 0 }, lastbq[4] = { 1, 0, 0, 0 }, lastcq[4] = { 1, 0, 0, 0 }; int lastaxis = -1, ageA = 100000, agebq = 100000, misrot = 0, misbody = 0; double m2r_q[4] = { 1, 0, 0, 0 }, m2r_t[3] = { 0, 0, 0 };
	uint32_t id = k_unTrackedDeviceIndexInvalid;
	PropertyContainerHandle_t cont = 0; VRInputComponentHandle_t hapt = 0;
	enum { NC = 40 };
	int nc = 0; VRInputComponentHandle_t ch[NC]; char code[NC][6]; float last[NC];
	double dfh_q[4] = { 1, 0, 0, 0 }, dfh_t[3] = { 0, 0, 0 };
	double lastcnt = -1; int stale = 100000; int lastbatt = -1; int src = -1;
	double mo_q[4] = { 1, 0, 0, 0 }, mo_t[3] = { 0, 0, 0 }; int mdbg = 0;   // desk-251: Meta pose -> SteamVR controller frame
	DriverPose_t pose = {};
	EVRInitError Activate(uint32_t unObjectId) override
	{
		id = unObjectId;
		PropertyContainerHandle_t c = cont = g_props->TrackedDeviceToPropertyContainer(id);
		const char *type = getenv("Q2VR_CTLTYPE"); if (!type || !*type) type = "oculus_touch";
		const char *prof = getenv("Q2VR_CTLPROFILE");
		const char *model = getenv("Q2VR_CTLMODEL"); if (!model || !*model) model = "oculus_quest2_controller_";
		char rm[160]; snprintf(rm, sizeof rm, "%s%s", model, slot ? "right" : "left");
		setStr(c, Prop_ModelNumber_String, slot ? "Quest 2 Touch (Right)" : "Quest 2 Touch (Left)");
		setStr(c, Prop_ManufacturerName_String, "Oculus");
		setStr(c, Prop_TrackingSystemName_String, "q2hmd");
		setStr(c, Prop_SerialNumber_String, slot ? "Q2CTL-RIGHT" : "Q2CTL-LEFT");
		setStr(c, Prop_ControllerType_String, type);
		setStr(c, Prop_InputProfilePath_String, prof && *prof ? prof : "{oculus}/input/touch_profile.json");
		setStr(c, Prop_RenderModelName_String, rm);
		setStr(c, Prop_RegisteredDeviceType_String, slot ? "q2hmd/Q2CTL-RIGHT" : "q2hmd/Q2CTL-LEFT");
		setVal<int32_t>(c, Prop_ControllerRoleHint_Int32, slot ? TrackedControllerRole_RightHand : TrackedControllerRole_LeftHand, k_unInt32PropertyTag);
		setVal<int32_t>(c, Prop_DeviceClass_Int32, TrackedDeviceClass_Controller, k_unInt32PropertyTag);
		setVal<bool>(c, Prop_DeviceProvidesBatteryStatus_Bool, true, k_unBoolPropertyTag);
		setVal<bool>(c, Prop_WillDriftInYaw_Bool, true, k_unBoolPropertyTag);   // desk-404: false while Meta's tracker drives the hand (set on source change)
		g_sysmirror = !strcmp(type, "oculus_touch");
		// input components: "path=source;..." (q2vrtest builds it from the type's input profile)
		const char *cl = getenv("Q2VR_CTLCOMP"); if (!cl || !*cl) cl = k_defcomp;
		char path[128];
		while (*cl && nc < NC && g_input) {
			int i = 0; while (*cl && *cl != '=' && *cl != ';' && *cl != ',' && i < 127) path[i++] = *cl++;
			path[i] = 0;
			char cd[6]; int j = 0;
			if (*cl == '=') { cl++; while (*cl && *cl != ';' && *cl != ',') { if (j < 5) cd[j++] = *cl; cl++; } }
			cd[j] = 0;
			if (*cl == ';' || *cl == ',') cl++;
			if (!path[0] || !cd[0]) continue;
			CtlIn z = {}; bool sc; ctl_val(cd, z, &sc);
			EVRInputError e = sc ? g_input->CreateScalarComponent(c, path, &ch[nc], VRScalarType_Absolute,
			                                                      (!strcmp(cd, "sx") || !strcmp(cd, "sy")) ? VRScalarUnits_NormalizedTwoSided : VRScalarUnits_NormalizedOneSided)
			                     : g_input->CreateBooleanComponent(c, path, &ch[nc]);
			if (e == VRInputError_None) { for (int k = 0; k < 6; k++) code[nc][k] = cd[k]; last[nc] = -9; nc++; }
		}
		if (g_input && g_input->CreateHapticComponent(c, "/output/haptic", &hapt) != VRInputError_None) hapt = 0;
		// the Frame's left Menu button ("view"): SteamVR maps a Touch game's left Menu to it
		if (!slot && !g_sysmirror && nc < NC && g_input && g_input->CreateBooleanComponent(c, "/input/view/click", &ch[nc]) == VRInputError_None)
			{ code[nc][0] = 'm'; code[nc][1] = 'n'; code[nc][2] = 0; last[nc] = -9; nc++; }
		// driver-from-head: rotX(60) * inverse(openxr_grip) for the Quest models; openxr_grip = rotX(20.6), (+-0.007, -0.0018, 0.102)
		bool questModel = true; { const char *a = model, *b = "oculus_quest"; while (*b) if (*a++ != *b++) { questModel = false; break; } }
		if (questModel) {
			double a = 60 * 3.14159265358979 / 360, g = 20.6 * 3.14159265358979 / 360;
			double r60[4] = { q_cos(a), q_sin(a), 0, 0 }, gi[4] = { q_cos(g), -q_sin(g), 0, 0 };
			double gt[3] = { slot ? -0.007 : 0.007, -0.00182941, 0.1019482 }, it[3];
			qrot(gi, gt, it); it[0] = -it[0]; it[1] = -it[1]; it[2] = -it[2];   // inverse(grip).t
			qmul(r60, gi, dfh_q); qrot(r60, it, dfh_t);
		}
		{   // desk-220: /var/lib/q2/ctl_model2raw "rx ry rz tx ty tz" (deg, m): LED-model frame -> SteamVR controller frame
			int fd = open("/var/lib/q2/ctl_model2raw", 0); char b[160]; long n = fd >= 0 ? read(fd, b, sizeof b - 1) : 0; if (fd >= 0) close(fd);
			double v[6] = { 0, 0, 0, 0, 0, 0 }; int nv = 0;
			if (n > 0) { b[n] = 0; const char *s = b; while (*s && nv < 6) { while (*s == ' ' || *s == '\n' || *s == '\t') s++; if (!*s) break;
				double sg = 1, x = 0, sc = 1; if (*s == '-') { sg = -1; s++; } while (*s >= '0' && *s <= '9') x = x * 10 + (*s++ - '0'); if (*s == '.') { s++; while (*s >= '0' && *s <= '9') { x = x * 10 + (*s++ - '0'); sc *= 10; } }
				v[nv++] = sg * x / sc; while (*s && *s != ' ' && *s != '\n' && *s != '\t') s++; } }
			const double D = 3.14159265358979 / 360;
			double qx[4] = { q_cos(v[0] * D), q_sin(v[0] * D), 0, 0 }, qy[4] = { q_cos(v[1] * D), 0, q_sin(v[1] * D), 0 }, qz[4] = { q_cos(v[2] * D), 0, 0, q_sin(v[2] * D) }, t1[4];
			qmul(qz, qy, t1); qmul(t1, qx, m2r_q); m2r_t[0] = v[3]; m2r_t[1] = v[4]; m2r_t[2] = v[5];
			if (nv) Log("q2hmd: %s controller: model->controller offset %.1f %.1f %.1f deg, %.3f %.3f %.3f m (ctl_model2raw)\n", slot ? "right" : "left", v[0], v[1], v[2], v[3], v[4], v[5]);
		}
		{   // desk-251: /var/lib/q2/meta_ctl_offset "rx ry rz tx ty tz" (deg, m, given for the LEFT hand; the right hand
			// gets the mirror image: ry, rz and tx flipped): Meta's controller pose -> SteamVR controller frame.  "0" = none.
			// desk-431: the default was none.  Meta's pose points along the aim ray; SteamVR's Touch models have that ray (openxr_aim)
			// at -39.4 deg about x and (0.007, -0.0389, 0.0095) m, and its inverse is 39.4 deg, (-0.007, 0.036, 0.017).  z = -0.04 is
			// what the Quest 1 port tuned by eye (q1_on_q2/src/driver_q2hmd_q1.cpp).  Not yet checked on a Quest 2.
			int fd = open("/var/lib/q2/meta_ctl_offset", 0); char b[160]; long n = fd >= 0 ? read(fd, b, sizeof b - 1) : 0; if (fd >= 0) close(fd);
			double v[6] = { 0, 0, 0, 0, 0, 0 }; int nv = 0;
			if (n > 0) { b[n] = 0; const char *s = b; while (*s && nv < 6) { while (*s == ' ' || *s == '\n' || *s == '\t') s++; if (!*s) break;
				double sg = 1, x = 0, sc = 1; if (*s == '-') { sg = -1; s++; } while (*s >= '0' && *s <= '9') x = x * 10 + (*s++ - '0'); if (*s == '.') { s++; while (*s >= '0' && *s <= '9') { x = x * 10 + (*s++ - '0'); sc *= 10; } }
				v[nv++] = sg * x / sc; while (*s && *s != ' ' && *s != '\n' && *s != '\t') s++; } }
			if (!nv) { v[0] = 39.4; v[3] = -0.007; v[4] = 0.035; v[5] = -0.04; }
			if (slot) { v[1] = -v[1]; v[2] = -v[2]; v[3] = -v[3]; }
			const double D = 3.14159265358979 / 360;
			double qx[4] = { q_cos(v[0] * D), q_sin(v[0] * D), 0, 0 }, qy[4] = { q_cos(v[1] * D), 0, q_sin(v[1] * D), 0 }, qz[4] = { q_cos(v[2] * D), 0, 0, q_sin(v[2] * D) }, t1[4];
			qmul(qz, qy, t1); qmul(t1, qx, mo_q); mo_t[0] = v[3]; mo_t[1] = v[4]; mo_t[2] = v[5];
			Log("q2hmd: %s controller: Meta pose offset %.1f %.1f %.1f deg, %.3f %.3f %.3f m%s\n", slot ? "right" : "left", v[0], v[1], v[2], v[3], v[4], v[5], nv ? " (meta_ctl_offset)" : " (default)");
		}
		if (QUEST3 && g_input) {   // the laser and the hand poses as fixed parts of the pose, not left to what the controller's model has: the laser runs along Meta's own pointing axis
			const double D = 3.14159265358979 / 360, back[4] = { mo_q[0], -mo_q[1], -mo_q[2], -mo_q[3] }, m = slot ? -1 : 1;
			double from[3] = { -mo_t[0], -mo_t[1], -mo_t[2] - 0.04 }, ray[3]; qrot(back, from, ray);
			const struct { const char *path; double q[4], t[3]; } parts[] = {
				{ "/pose/tip", { back[0], back[1], back[2], back[3] }, { ray[0], ray[1], ray[2] } },
				{ "/pose/openxr_aim", { back[0], back[1], back[2], back[3] }, { ray[0], ray[1], ray[2] } },
				{ "/pose/openxr_grip", { q_cos(20.6 * D), q_sin(20.6 * D), 0, 0 }, { 0.007 * m, -0.00182941, 0.1019482 } },
				{ "/pose/grip", { q_cos(20.6 * D), q_sin(20.6 * D), 0, 0 }, { 0.007 * m, -0.00182941, 0.1019482 } },
				{ "/pose/handgrip", { q_cos(5.037 * D), q_sin(5.037 * D), 0, 0 }, { 0, 0.003, 0.097 } } };
			for (const auto &part : parts) {
				VRInputComponentHandle_t h = 0; EVRInputError e = g_input->CreatePoseComponent(c, part.path, &h);
				HmdMatrix34_t mat; double axis[3];
				for (int k = 0; k < 3; k++) { const double unit[3] = { k == 0 ? 1.0 : 0, k == 1 ? 1.0 : 0, k == 2 ? 1.0 : 0 }; qrot(part.q, unit, axis); for (int i = 0; i < 3; i++) mat.m[i][k] = (float)axis[i]; }
				for (int i = 0; i < 3; i++) mat.m[i][3] = (float)part.t[i];
				if (e == VRInputError_None) e = g_input->UpdatePoseComponent(h, &mat, 0);
				Log("q2hmd: %s %s: %.3f %.3f %.3f m, result %d\n", slot ? "right" : "left", part.path, part.t[0], part.t[1], part.t[2], (int)e);
			}
		}
		Log("q2hmd: %s controller (%s, %s, model %s) activated id %u, %d input components\n", slot ? "right" : "left", type,
		    prof && *prof ? prof : "{oculus}/input/touch_profile.json", rm, id, nc);
		return VRInitError_None;
	}
	void Deactivate() override { id = k_unTrackedDeviceIndexInvalid; }
	void EnterStandby() override {}
	void *GetComponent(const char *) override { return nullptr; }
	void DebugRequest(const char *, char *buf, uint32_t n) override { if (n) buf[0] = 0; }
	DriverPose_t GetPose() override { Lock lk(&g_poselock); return pose; }
	// pose thread, 500 Hz
	void Update(const double qh[4], const double hp[3])
	{
		if (id == k_unTrackedDeviceIndexInvalid) return;
		// A controller that lies still sends only 2 packets a second (measured: 22 to 25 in 10 s), a held trigger included: buttons count for 2 s.
		// A cleared slot (the hand is gone) lets go at once.
		enum { CTL_STALE_TICKS = 1000 };
		double o[16]; bool have = read_ctl(slot, o);
		if (have && o[0] != lastcnt) { lastcnt = o[0]; stale = 0; }
		else { if (!have) lastcnt = -1; if (stale < 100000) stale++; }   // cleared slot: next packet is fresh even if its count restarts
		bool btn = have && stale < CTL_STALE_TICKS;         // controller data fresh within 2 s
		double m[14]; bool meta;
		{ Lock lk(&g_poselock); meta = g_mctl_ok[slot]; for (int i = 0; i < 14; i++) m[i] = g_mctl[slot][i]; }   // desk-251: pose from Meta's tracker (q2metapose)
		// desk-397: a benchmark (tools/q2laserbench.py) can take the right hand over even while the real controller is
		// awake: magic 'FRCE' at /dev/shm/q2ptr + 48 while it drives the pointer
		double ptf[5];
		if (slot == 1 && read_ptr(ptf) && g_ptr && g_ptr[12] == 0x45435246u) { btn = false; meta = false; }
		bool real = btn || meta;
		double pt[5] = { 0, 0, 0, 0, 0 };
		bool mouse = !real && slot == 1 && read_ptr(pt);
		int nsrc = meta ? (btn ? 3 : 4) : btn ? 1 : mouse ? 2 : 0;
		if (nsrc != src) { Log("q2hmd: %s hand now %s\n", slot ? "right" : "left", nsrc == 3 ? "Meta's tracking + Touch buttons" : nsrc == 4 ? "Meta's tracking (no button data)" :
		    nsrc == 1 ? "the Touch controller" : nsrc == 2 ? "the mouse pointer" : "not tracking");
			// desk-404: SteamVR's OpenXR client sets XR_SPACE_LOCATION_POSITION_VALID only when WillDriftInYaw is false.
			// With it always true, Android apps (Lepton) got the controllers' rotation but a position of 0 (on the floor).
			// Meta's tracker is full 6DoF; only the older own-tracking / mouse paths drift.
			if (cont) setVal<bool>(cont, Prop_WillDriftInYaw_Bool, !(nsrc == 3 || nsrc == 4), k_unBoolPropertyTag);
			src = nsrc; }
		DriverPose_t p = {};
		p.qWorldFromDriverRotation.w = 1; p.qRotation.w = 1; p.willDriftInYaw = true;
		p.qDriverFromHeadRotation.w = dfh_q[0]; p.qDriverFromHeadRotation.x = dfh_q[1];
		p.qDriverFromHeadRotation.y = dfh_q[2]; p.qDriverFromHeadRotation.z = dfh_q[3];
		for (int i = 0; i < 3; i++) p.vecDriverFromHeadTranslation[i] = dfh_t[i];
		CtlIn in = {};
		double aim[4] = { 1, 0, 0, 0 }, pos[3];
		if (meta) {
			// desk-251: Meta's own controller tracking - orientation, position and velocities as Meta has them (already
			// predicted to now and in the head's world/origin); buttons from q2ctlinput when it has them
			for (int i = 0; i < 4; i++) aim[i] = m[1 + i];
			for (int i = 0; i < 3; i++) {
				pos[i] = m[5 + i];
				double v = m[8 + i], w = m[11 + i];
				p.vecVelocity[i] = (v == v && v > -20 && v < 20) ? v : 0; p.vecAngularVelocity[i] = (w == w && w > -60 && w < 60) ? w : 0;
			}
			p.willDriftInYaw = false;
			p.qDriverFromHeadRotation.w = mo_q[0]; p.qDriverFromHeadRotation.x = mo_q[1]; p.qDriverFromHeadRotation.y = mo_q[2]; p.qDriverFromHeadRotation.z = mo_q[3];
			for (int i = 0; i < 3; i++) p.vecDriverFromHeadTranslation[i] = mo_t[i];
			if (btn) {
				in.trig = o[8]; in.grip = o[9]; in.sx = o[10]; in.sy = o[11]; in.btn = (uint32_t)o[12]; in.touch = (uint32_t)o[13];
				int b = (int)o[14];
				if (b != lastbatt && b >= 0) { lastbatt = b; setVal<float>(cont, Prop_DeviceBatteryPercentage_Float, b / 100.0f, k_unFloatPropertyTag); }
			}
			if (++mdbg % 5000 == 1) {
				double rel[3], hq[4] = { qh[0], -qh[1], -qh[2], -qh[3] }, d[3]; for (int i = 0; i < 3; i++) d[i] = pos[i] - hp[i]; qrot(hq, d, rel);
				Log("q2hmd: %s (Meta) head frame %+.2f %+.2f %+.2f m, q %.3f %.3f %.3f %.3f, buttons %s\n", slot ? "right" : "left", rel[0], rel[1], rel[2],
				    aim[0], aim[1], aim[2], aim[3], btn ? "yes" : "no");
			}
		} else if (btn) {
			aim[0] = o[1]; aim[1] = o[2]; aim[2] = o[3]; aim[3] = o[4];
			in.trig = o[8]; in.grip = o[9]; in.sx = o[10]; in.sy = o[11]; in.btn = (uint32_t)o[12]; in.touch = (uint32_t)o[13];
			for (int i = 0; i < 3; i++) p.vecAngularVelocity[i] = o[5 + i];
			double yq[4], e[3], f[3]; q_yaw(qh, yq);
			const double el[3] = { slot ? 0.17 : -0.17, -0.45, -0.05 }, fa[3] = { 0, 0, -0.30 };
			qrot(yq, el, e); qrot(aim, fa, f);
			for (int i = 0; i < 3; i++) pos[i] = hp[i] + e[i] + f[i];
			// desk-222 camera position.  q2ctltrack (v3) also gives the position and rotation already turned into the world
			// with the head orientation AT THE MOMENT OF THE FIT (so turning the head does not drag the controllers).
			// A position+velocity filter runs here at 500 Hz: between camera updates (30/s) the controller keeps moving
			// at its measured speed instead of stepping, and each update is treated as ~35 ms old (camera + processing).
			// Lost: it holds where it was (velocity fading out) for 1.5 s, then fades to the arm model over ~1 s.
			double cp[3], cc, cw[3], cwq[4]; bool haveworld = false;
			if (read_ctlpos(slot, cp, &cc)) {
				haveworld = read_ctlworld(slot, cw, cwq);
				bool fresh = cc != camcnt;
				if (fresh) { camcnt = cc; camstale = 0; } else if (camstale < 100000) camstale++;
				double wp[3]; if (haveworld) for (int i = 0; i < 3; i++) wp[i] = cw[i]; else qrot(qh, cp, wp);
				const double dt = 0.002, L = 0.035, T = 1.0 / 30;
				for (int i = 0; i < 3; i++) fpos[i] += fvel[i] * dt;            // predict to now
				if (fresh) {
					double m[3]; for (int i = 0; i < 3; i++) m[i] = hp[i] + wp[i];
					double e2 = 0; for (int i = 0; i < 3; i++) { double d = m[i] - fpos[i]; e2 += d * d; }
					if (!fvalid || sincecam > 150 || e2 > 0.4 * 0.4) {           // (re)start: jump there
						for (int i = 0; i < 3; i++) { fpos[i] = m[i]; fvel[i] = 0; } fvalid = true; nsnap++;
					} else {
						for (int i = 0; i < 3; i++) {
							double r = m[i] - (fpos[i] - fvel[i] * L);           // measurement vs the estimate at its own time
							fpos[i] += 0.55 * r; fvel[i] += 0.35 * r / T;
							if (fvel[i] > 4) fvel[i] = 4; if (fvel[i] < -4) fvel[i] = -4;
						}
					}
					sincecam = 0;
					if (!camuse) { Log("q2hmd: %s hand: position from the cameras\n", slot ? "right" : "left"); camuse = true; }
				} else if (sincecam < 100000) sincecam++;
				if (sincecam > 50) for (int i = 0; i < 3; i++) fvel[i] *= 0.985;     // no update for 0.1 s: stop extrapolating
				if (camuse && sincecam > 750) { Log("q2hmd: %s hand: cameras lost it for 1.5 s, arm model\n", slot ? "right" : "left"); camuse = false; }
				double target = fvalid && sincecam <= 750 ? 1.0 : 0.0;
				camw += (target - camw) * (target > camw ? 0.05 : 0.002);
				if (fvalid && camw > 0.001) for (int i = 0; i < 3; i++) pos[i] = pos[i] * (1 - camw) + fpos[i] * camw;
				if (++camdbg % 2500 == 0) {
					double rel[3], hq[4] = { qh[0], -qh[1], -qh[2], -qh[3] }, d[3]; for (int i = 0; i < 3; i++) d[i] = fpos[i] - hp[i]; qrot(hq, d, rel);
					Log("q2hmd: %s position: %s, head frame %+.2f %+.2f %+.2f, speed %.2f m/s, restarts %u, world-frame data %s\n", slot ? "right" : "left",
					    sincecam < 125 ? "tracking" : sincecam <= 750 ? "holding" : "arm model", rel[0], rel[1], rel[2],
					    __builtin_sqrt(fvel[0] * fvel[0] + fvel[1] * fvel[1] + fvel[2] * fvel[2]), nsnap, haveworld ? "yes" : "no");
				}
			}
			// desk-220 orientation.  Modes: 2 = controller IMU in the LED-model frame (axes learned by q2ctltrack) with its
			// heading pulled toward the cameras' heading; 1 = camera orientation alone (IMU axes not learned yet);
			// 0 = the old IMU aim (no camera orientation yet).
			{
				double cq[4], A[9]; int axis = -1; bool vfresh = false;
				if (read_ctlrot(slot, cq, A, &axis)) {
					for (int i = 0; i < 9; i++) lastA[i] = A[i]; for (int i = 0; i < 4; i++) lastcq[i] = cq[i]; lastaxis = axis; ageA = 0;
					if (camcnt != visrot) { visrot = camcnt; visstale = 0; vfresh = true; } else if (visstale < 100000) visstale++;
				} else { misrot++; if (ageA < 100000) ageA++; if (visstale < 100000) visstale++; }
				if (ageA < 250) { for (int i = 0; i < 9; i++) A[i] = lastA[i]; for (int i = 0; i < 4; i++) cq[i] = lastcq[i]; axis = lastaxis; }
				bool vok = visstale < 125 && camstale < 125;        // camera pose fresh (0.25 s)
				double vw[4]; if (vok || vfresh) { if (haveworld) for (int i = 0; i < 4; i++) vw[i] = cwq[i]; else qmul(qh, cq, vw); }
				double bq[4]; int mode = 0;
				if (read_ctlbody(slot, bq)) { for (int i = 0; i < 4; i++) lastbq[i] = bq[i]; agebq = 0; }
				else { misbody++; if (agebq < 100000) agebq++; for (int i = 0; i < 4; i++) bq[i] = lastbq[i]; }
				if (axis >= 0 && agebq < 250) {
					double At[9] = { A[0], A[3], A[6], A[1], A[4], A[7], A[2], A[5], A[8] }, qa[4]; m2q(At, qa); qnorm4(qa);
					double qi[4]; qmul(bq, qa, qi);                  // IMU orientation of the model frame (heading not yet right)
					if (vfresh && camstale < 125) {
						double cur[4]; qmul(yawc, qi, cur);
						double inv[4] = { cur[0], -cur[1], -cur[2], -cur[3] }, D[4]; qmul(vw, inv, D);   // camera * inverse(imu)
						double tw[4] = { D[0], 0, D[2], 0 }; qnorm4(tw);                      // heading part (about up)
						double tinv[4] = { tw[0], -tw[1], -tw[2], -tw[3] }, sw[4]; qmul(tinv, D, sw);   // tilt part
						if (sw[0] * sw[0] > 0.883) {                    // tilt agrees within ~40 deg: correct the heading
							double ny[4]; qmul(tw, yawc, ny);
							if (!yawset) { for (int i = 0; i < 4; i++) yawc[i] = ny[i]; yawset = true; } else qblend(yawc, ny, 0.08);
							nyaw++; tiltsum += 2 * __builtin_sqrt(1 - (sw[0] * sw[0] > 1 ? 1 : sw[0] * sw[0])) * 57.3;
						} else ntiltrej++;
					}
					qmul(yawc, qi, aim); mode = 2;
				} else if (vok) {
					if (rotmode != 1) { for (int i = 0; i < 4; i++) visq[i] = vw[i]; }
					else if (vfresh) qblend(visq, vw, 0.5);
					for (int i = 0; i < 4; i++) aim[i] = visq[i]; mode = 1;
				}
				if (mode != rotmode) {
					Log("q2hmd: %s controller orientation: %s\n", slot ? "right" : "left", mode == 2 ? "controller IMU, heading from the cameras" :
					    mode == 1 ? "cameras only (IMU axes not learned yet - move the controller around in view)" : "controller IMU only (old aim)");
					rotmode = mode;
				}
				if (mode) {                                      // aim now holds the LED-model frame: no aim->raw offset
					p.qDriverFromHeadRotation.w = m2r_q[0]; p.qDriverFromHeadRotation.x = m2r_q[1];
					p.qDriverFromHeadRotation.y = m2r_q[2]; p.qDriverFromHeadRotation.z = m2r_q[3];
					for (int i = 0; i < 3; i++) p.vecDriverFromHeadTranslation[i] = m2r_t[i];
				}
				if (camdbg % 2500 == 1)
					Log("q2hmd: %s orientation mode %d, IMU axis %d, heading updates %u (tilt diff avg %.1f deg), rejected %u, read misses camera %d imu %d\n", slot ? "right" : "left",
					    mode, axis, nyaw, nyaw ? tiltsum / nyaw : 0.0, ntiltrej, misrot, misbody);
			}
			int b = (int)o[14];
			if (b != lastbatt && b >= 0) { lastbatt = b; setVal<float>(cont, Prop_DeviceBatteryPercentage_Float, b / 100.0f, k_unFloatPropertyTag); }
		} else if (mouse) {
			// laser direction: head orientation, then the mouse's yaw (about up) and pitch (about right)
			double yq[4] = { q_cos(pt[0] / 2), 0, q_sin(pt[0] / 2), 0 }, pq[4] = { q_cos(pt[1] / 2), q_sin(pt[1] / 2), 0, 0 }, t[4];
			qmul(qh, yq, t); qmul(t, pq, aim);
			// desk-430: 'GAZE' at /dev/shm/q2ptr + 56 (q2buttons, while a menu is open and no controller is on): the laser runs
			// from behind the head through its centre, so it hits what q2vrdash's centre dot covers at any distance
			bool gaze = g_ptr && g_ptr[14] == 0x455a4147u;
			const double off[3] = { gaze ? 0 : 0.12, gaze ? 0 : -0.18, gaze ? 0.3 : -0.25 }; double of[3]; qrot(qh, off, of);
			for (int i = 0; i < 3; i++) pos[i] = hp[i] + of[i];
			uint32_t bt = (uint32_t)pt[2];                 // bit0 trigger, bit1 B, bit2 A, bit3 system, bit4 stick click
			in.trig = bt & 1; in.btn = ((bt >> 2) & 1) | (((bt >> 1) & 1) << 1) | (((bt >> 4) & 1) << 2) | (((bt >> 3) & 1) << 3);
			in.sx = pt[3]; in.sy = pt[4];
		} else {
			pos[0] = hp[0]; pos[1] = hp[1] - 0.5; pos[2] = hp[2];
		}
		if (!slot) { in.btn = (in.btn & ~16u) | ((in.btn & 8u) << 1); if (apkgame()) in.btn &= ~8u; }
		if (pcstream()) in.btn &= ~8u;                     // desk-442: q2vrdash does the menu buttons then
		if (slot == 1) g_rightsys = (in.btn >> 3) & 1;
		else if (g_sysmirror && g_rightsys) in.btn |= 8;    // Touch dashboard bindings only bind the left system button
		p.qRotation.w = aim[0]; p.qRotation.x = aim[1]; p.qRotation.y = aim[2]; p.qRotation.z = aim[3];
		for (int i = 0; i < 3; i++) p.vecPosition[i] = pos[i];
		p.poseIsValid = real || mouse; p.deviceIsConnected = real || mouse;
		p.result = (real || mouse) ? TrackingResult_Running_OK : TrackingResult_Running_OutOfRange;
		if (g_vel_local) {                                 // world -> the controller's own axes (g_vel_local)
			const double qc[4] = { aim[0], -aim[1], -aim[2], -aim[3] }, ww[3] = { p.vecAngularVelocity[0], p.vecAngularVelocity[1], p.vecAngularVelocity[2] };
			qrot(qc, ww, p.vecAngularVelocity);
		}
		if (meta) p.poseTimeOffset -= g_ahead;
		{ Lock lk(&g_poselock); pose = p; }
		g_host->TrackedDevicePoseUpdated(id, p, sizeof p);
		for (int k = 0; k < nc; k++) {
			bool sc; float v = ctl_val(code[k], in, &sc);
			if (v == last[k]) continue;
			last[k] = v;
			if (sc) g_input->UpdateScalarComponent(ch[k], v, 0); else g_input->UpdateBooleanComponent(ch[k], v != 0, 0);
		}
	}
};
static Q2Ctl *g_ctldev[2];

// desk-455: vibration.  SteamVR's event goes into /dev/shm/q2haptic, a pipe that q2haptics-run makes; its q2haptics gives it to Meta's own
// tracking service, which talks to the controllers.  Opened for reading as well: writing then never ends SteamVR with a SIGPIPE.
struct HapticMsg { int32_t hand; float amp; int64_t until_ns; };
static void haptic(const VREvent_HapticVibration_t &h)
{
	static int fd = -1;
	for (int s = 0; s < 2; s++) {
		Q2Ctl *d = g_ctldev[s];
		if (!d || !d->hapt || (h.containerHandle != d->cont && h.componentHandle != d->hapt)) continue;
		if (fd < 0 && (fd = open("/dev/shm/q2haptic", 02 | 04000 | 02000000 /*O_RDWR|O_NONBLOCK|O_CLOEXEC*/)) < 0) return;
		float t = h.fDurationSeconds, a = h.fAmplitude;
		t = t > 2 ? 2 : t > 0.02f ? t : 0.02f;      // a click of the menu is shorter than the motor can follow
		HapticMsg m = { s, a > 1 ? 1 : a > 0 ? a : 0, mono_ns() + (int64_t)(t * 1e9f) };
		(void)!write(fd, &m, sizeof m);
		return;
	}
}

// eye separation in mm from /var/lib/q2/ipdmm (Ctrl+Alt+[ / Ctrl+Alt+] change it while VR runs); 0 = none set
static int ipd_file()
{
	int fd = open("/var/lib/q2/ipdmm", 0); if (fd < 0) return 0;
	char b[16]; long n = read(fd, b, sizeof b - 1); close(fd); if (n <= 0) return 0;
	int v = 0; for (long i = 0; i < n && b[i] >= '0' && b[i] <= '9'; i++) v = v * 10 + (b[i] - '0');
	return v >= 50 && v <= 80 ? v : 0;
}
// ---- experimental q2room calibration / SteamVR Chaperone (NOT Meta Guardian) --------------------------------
// GATED OUT OF PRODUCTION AT COMPILE TIME. Enable only for validation builds with
// -DQ2HMD_EXPERIMENTAL_ROOM_CALIBRATION=1; no runtime file or environment switch can enable it.
// Not production-safe yet: review found inconsistent standing/setup transforms, an unverified floor, no trustworthy
// calibration producer and missed relocalisation. Production builds compile out the q2room reader, writer, session
// interface, polling and geometry publication; they publish no driver-provided Chaperone property, leave ordinary
// SteamVR-native room setup available, and log honest uncalibrated status.
#ifndef Q2HMD_EXPERIMENTAL_ROOM_CALIBRATION
#define Q2HMD_EXPERIMENTAL_ROOM_CALIBRATION 0
#endif
#if Q2HMD_EXPERIMENTAL_ROOM_CALIBRATION
// A driver-provided Chaperone is only honest when it describes a calibrated room in the current tracking frame.
// This driver does not invent walls or a play area: without a valid current-session calibration it sets no
// Prop_DriverProvidedChaperoneJson_String, leaving SteamVR's own room setup available, and logs "uncalibrated".
//
// Interface (all in /dev/shm, so a calibration never survives a reboot):
//   driver publishes /dev/shm/q2room.session (read-only for calibration tools):
//     q2room_session 1
//     session <16 lowercase hex>
//     source <none|meta6dof|fallback3dof>
//     epoch <u32>
//     end
//   The session token is derived from this driver run and rotated whenever the tracking frame changes (tracking
//   source switch or q2metapose stream restart).  Only source meta6dof (Meta's 6DoF tracker, q2metapose's first good
//   pose put at raw (0,1.6,0)) has positional tracking for a room-scale boundary; the 3DoF fallback has none.
//
//   calibration input /dev/shm/q2room (written atomically by a calibration producer in the current session):
//     q2room 1
//     session <token copied from /dev/shm/q2room.session>
//     center <cx> <cz>       # room rectangle centre, raw tracking x/z, metres
//     size <width> <depth>   # calibrated rectangular wall footprint, metres (0.5..30 each)
//     yaw_deg <degrees>      # rotation of the rectangle in raw tracking frame, -180..180, right-handed about +Y
//     floor <y>              # raw tracking y of the calibrated floor, -2.0..1.2 m
//     height <h>             # wall height above the floor, 0.5..10 m
//     end
//   The rectangle is rotated into raw coordinates by the driver (R_y(yaw): x' = cos*x + sin*z, z' = -sin*x + cos*z),
//   so setup_standing2 stays yaw 0 while collision_bounds are the four vertical wall quads around the calibrated room
//   relative to its centre.  Standing keeps the floor at calibrated y; seated keeps the existing 1.6 m eye-height
//   relation so seated mode is unchanged.  The driver never claims the boundary is Meta's Guardian.
static const char *const k_room_calib_path = "/dev/shm/q2room";
static const char *const k_room_session_path = "/dev/shm/q2room.session";
struct Q2RoomCalib { char session[17]; double cx, cz, width, depth, yaw_deg, floor_y, height; };
static uint64_t g_room_seed; static bool g_room_seeded;
static volatile uint8_t *g_room_session_map;
static uint64_t room_mix64(uint64_t z)
{
	z += 0x9e3779b97f4a7c15ull;
	z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ull;
	z = (z ^ (z >> 27)) * 0x94d049bb133111ebull;
	return z ^ (z >> 31);
}
static void room_hex16(uint64_t v, char out[17])
{
	static const char h[] = "0123456789abcdef";
	for (int i = 15; i >= 0; i--) { out[i] = h[v & 15]; v >>= 4; }
	out[16] = 0;
}
static bool room_prefix(const char *s, const char *pre, const char **rest)
{
	while (*pre) if (*s++ != *pre++) return false;
	*rest = s; return true;
}
static bool room_num(const char *&p, const char *e, double *out)
{
	while (p < e && (*p == ' ' || *p == '\t')) p++;
	if (p >= e) return false;
	double sg = 1; if (*p == '-') { sg = -1; p++; }
	if (p >= e || *p < '0' || *p > '9') return false;
	double v = 0; int nd = 0;
	while (p < e && *p >= '0' && *p <= '9') { if (++nd > 12) return false; v = v * 10 + (*p - '0'); p++; }
	if (p < e && *p == '.') {
		p++; int nf = 0; double sc = 0.1;
		while (p < e && *p >= '0' && *p <= '9') { if (++nf > 9) return false; v += (*p - '0') * sc; sc *= 0.1; p++; }
		if (!nf) return false;
	}
	v *= sg;
	if (!(v == v) || v > 1e9 || v < -1e9) return false;
	*out = v; return true;
}
static bool room_tail(const char *p, const char *e)
{
	while (p < e && (*p == ' ' || *p == '\t')) p++;
	return p >= e;
}
static bool room_num_line(const char *line, const char *key, double *a, double *b, int n)
{
	const char *p; if (!room_prefix(line, key, &p)) return false;
	const char *e = line; while (*e) e++;
	if (!room_num(p, e, a)) return false;
	if (n == 2 && !room_num(p, e, b)) return false;
	return room_tail(p, e);
}
static bool room_next_line(const char *&p, const char *e, char *out, int cap)
{
	if (p >= e) return false;
	const char *q = p; while (q < e && *q != '\n') q++;
	long n = (long)(q - p); if (n > 0 && p[n - 1] == '\r') n--;
	if (n < 0 || n >= cap) return false;
	for (long i = 0; i < n; i++) out[i] = p[i];
	out[n] = 0;
	p = (q < e && *q == '\n') ? q + 1 : q;
	return true;
}
static bool room_parse_calib(const char *text, long len, Q2RoomCalib *c, const char **why)
{
	const char *p = text, *e = text + len; char line[256];
	if (!room_next_line(p, e, line, sizeof line) || strcmp(line, "q2room 1")) { *why = "bad header"; return false; }
	if (!room_next_line(p, e, line, sizeof line)) { *why = "truncated"; return false; }
	const char *rest;
	if (!room_prefix(line, "session ", &rest)) { *why = "missing session"; return false; }
	int n = 0; while (rest[n]) n++;
	if (n != 16) { *why = "bad session token"; return false; }
	for (int i = 0; i < 16; i++) { char ch = rest[i]; if (!((ch >= '0' && ch <= '9') || (ch >= 'a' && ch <= 'f'))) { *why = "bad session token"; return false; } c->session[i] = ch; }
	c->session[16] = 0;
	if (!room_next_line(p, e, line, sizeof line) || !room_num_line(line, "center ", &c->cx, &c->cz, 2)) { *why = "bad centre"; return false; }
	if (!room_next_line(p, e, line, sizeof line) || !room_num_line(line, "size ", &c->width, &c->depth, 2)) { *why = "bad size"; return false; }
	if (!room_next_line(p, e, line, sizeof line) || !room_num_line(line, "yaw_deg ", &c->yaw_deg, 0, 1)) { *why = "bad yaw"; return false; }
	if (!room_next_line(p, e, line, sizeof line) || !room_num_line(line, "floor ", &c->floor_y, 0, 1)) { *why = "bad floor"; return false; }
	if (!room_next_line(p, e, line, sizeof line) || !room_num_line(line, "height ", &c->height, 0, 1)) { *why = "bad height"; return false; }
	if (!room_next_line(p, e, line, sizeof line) || strcmp(line, "end")) { *why = "missing end"; return false; }
	while (room_next_line(p, e, line, sizeof line)) { if (line[0]) { *why = "data after end"; return false; } }
	return true;
}
static bool room_validate_calib(const Q2RoomCalib *c, const char **why)
{
	if (!(c->width >= 0.5 && c->width <= 30.0)) { *why = "width out of range"; return false; }
	if (!(c->depth >= 0.5 && c->depth <= 30.0)) { *why = "depth out of range"; return false; }
	if (!(c->height >= 0.5 && c->height <= 10.0)) { *why = "height out of range"; return false; }
	if (!(c->floor_y >= -2.0 && c->floor_y <= 1.2)) { *why = "floor out of range"; return false; }
	if (!(c->yaw_deg >= -180.0 && c->yaw_deg <= 180.0)) { *why = "yaw out of range"; return false; }
	if (!(c->cx >= -30.0 && c->cx <= 30.0 && c->cz >= -30.0 && c->cz <= 30.0)) { *why = "centre out of range"; return false; }
	return true;
}
// sin/cos of an angle in degrees: reduce to [-45,45] and use the existing polynomial helpers (accurate there, no libm)
static void room_sincos_deg(double deg, double *s, double *c)
{
	int q = 0;
	while (deg > 45.0) { deg -= 90.0; q++; }
	while (deg < -45.0) { deg += 90.0; q--; }
	const double D2R = 3.14159265358979 / 180.0;
	double sr = q_sin(deg * D2R), cr = q_cos(deg * D2R);
	q %= 4; if (q < 0) q += 4;
	if (q == 0) { *s = sr; *c = cr; }
	else if (q == 1) { *s = cr; *c = -sr; }
	else if (q == 2) { *s = -sr; *c = -cr; }
	else { *s = -cr; *c = sr; }
}
static bool room_jstr(char *b, int cap, int *len, const char *s)
{
	while (*s) { if (*len >= cap - 1) return false; b[(*len)++] = *s++; }
	b[*len] = 0; return true;
}
static bool room_jnum(char *b, int cap, int *len, double v)
{
	if (!(v == v) || v > 1e9 || v < -1e9) return false;
	if (v > -0.0000005 && v < 0.0000005) v = 0;
	char t[48]; int n = snprintf(t, sizeof t, "%.6f", v);
	if (n <= 0 || n >= (int)sizeof t) return false;
	return room_jstr(b, cap, len, t);
}
static bool room_jvec3(char *b, int cap, int *len, double x, double y, double z)
{
	return room_jstr(b, cap, len, "[") && room_jnum(b, cap, len, x) && room_jstr(b, cap, len, ",") &&
	       room_jnum(b, cap, len, y) && room_jstr(b, cap, len, ",") && room_jnum(b, cap, len, z) && room_jstr(b, cap, len, "]");
}
static void room_iso_time(char *out, int cap)
{
	q2ts t = { 0, 0 }; clock_gettime(0 /*CLOCK_REALTIME*/, &t);
	long sec = t.tv_sec; if (sec < 0) sec = 0;
	long days = sec / 86400, rem = sec % 86400;
	int hh = (int)(rem / 3600), mm = (int)((rem % 3600) / 60), ss = (int)(rem % 60);
	long z = days + 719468;
	long era = (z >= 0 ? z : z - 146096) / 146097;
	long doe = z - era * 146097;
	long yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
	long y = yoe + era * 400;
	long doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
	long mp = (5 * doy + 2) / 153;
	int d = (int)(doy - (153 * mp + 2) / 5 + 1);
	int m = (int)(mp + (mp < 10 ? 3 : -9));
	if (m <= 2) y++;
	snprintf(out, cap, "%04d-%02d-%02dT%02d:%02d:%02dZ", (int)y, m, d, hh, mm, ss);
}
static bool room_build_json(const Q2RoomCalib *c, char *out, int cap, const char **why)
{
	int len = 0;
	double s, co; room_sincos_deg(c->yaw_deg, &s, &co);
	static const double lx[4] = { -1, -1, 1, 1 }, lz[4] = { -1, 1, 1, -1 };
	double px[4], pz[4];
	for (int i = 0; i < 4; i++) {
		double x = lx[i] * c->width * 0.5, z = lz[i] * c->depth * 0.5;
		px[i] = co * x + s * z; pz[i] = -s * x + co * z;       // relative to the room centre, raw axes
	}
	char ts[40]; room_iso_time(ts, sizeof ts);
	out[0] = 0;
	bool ok = room_jstr(out, cap, &len, "{\"jsonid\":\"chaperone_info\",\"version\":5,\"universes\":[{\"universeID\":\"440\",\"time\":\"") &&
		room_jstr(out, cap, &len, ts) &&
		room_jstr(out, cap, &len, "\",\"play_area\":[") && room_jnum(out, cap, &len, c->width) && room_jstr(out, cap, &len, ",") &&
		room_jnum(out, cap, &len, c->depth) &&
		room_jstr(out, cap, &len, "],\"standing\":{\"translation\":[") && room_jstr(out, cap, &len, "0.0,") &&
		room_jnum(out, cap, &len, -c->floor_y) && room_jstr(out, cap, &len, ",0.0],\"yaw\":0.0},\"seated\":{\"translation\":[0.0,-1.6,0.0],\"yaw\":0.0},\"setup_standing2\":{\"translation\":[") &&
		room_jnum(out, cap, &len, -c->cx) && room_jstr(out, cap, &len, ",") && room_jnum(out, cap, &len, -c->floor_y) && room_jstr(out, cap, &len, ",") &&
		room_jnum(out, cap, &len, -c->cz) && room_jstr(out, cap, &len, "],\"yaw\":0.0},\"collision_bounds\":[");
	for (int i = 0; ok && i < 4; i++) {
		int j = (i + 1) & 3;
		if (i) ok = room_jstr(out, cap, &len, ",");
		ok = ok && room_jstr(out, cap, &len, "[") &&
			room_jvec3(out, cap, &len, px[i], 0.0, pz[i]) && room_jstr(out, cap, &len, ",") &&
			room_jvec3(out, cap, &len, px[i], c->height, pz[i]) && room_jstr(out, cap, &len, ",") &&
			room_jvec3(out, cap, &len, px[j], c->height, pz[j]) && room_jstr(out, cap, &len, ",") &&
			room_jvec3(out, cap, &len, px[j], 0.0, pz[j]) && room_jstr(out, cap, &len, "]");
	}
	ok = ok && room_jstr(out, cap, &len, "]}]}");
	if (!ok) { *why = "calibration too large"; return false; }
	return true;
}
static int room_read_file(const char *path, char *buf, int cap, int *len)
{
	int fd = open(path, 0 /*O_RDONLY*/);
	if (fd < 0) return -1;
	long n = 0;
	while (n < cap - 1) {
		long r = read(fd, buf + n, (unsigned long)(cap - 1 - n));
		if (r <= 0) break;
		n += r;
	}
	if (n == cap - 1) { char x; if (read(fd, &x, 1) > 0) { close(fd); return -2; } }
	close(fd); buf[n] = 0; *len = (int)n; return 0;
}
static bool room_session_publish(uint64_t token, int src, uint32_t epoch)
{
	if (!g_room_session_map) {
		int fd = open(k_room_session_path, 2 /*O_RDWR*/ | 0100 /*O_CREAT*/ | 02000000 /*O_CLOEXEC*/, 0666);
		if (fd < 0) return false;
		ftruncate(fd, 4096);
		void *m = mmap(0, 4096, 3 /*PROT_READ|PROT_WRITE*/, 1 /*MAP_SHARED*/, fd, 0);
		close(fd);
		if (m == (void *)-1) return false;
		g_room_session_map = (volatile uint8_t *)m;
		Log("q2hmd: room calibration session interface ready (%s)\n", k_room_session_path);
	}
	char hx[17]; room_hex16(token, hx);
	char s[160];
	int n = snprintf(s, sizeof s, "q2room_session 1\nsession %s\nsource %s\nepoch %u\nend\n", hx,
	                 src == 1 ? "meta6dof" : src == 2 ? "fallback3dof" : "none", (unsigned)epoch);
	if (n <= 0 || n >= (int)sizeof s) return false;
	for (int i = 0; i < 256; i++) g_room_session_map[i] = i < n ? (uint8_t)s[i] : 0;
	return true;
}
static void eraseVal(PropertyContainerHandle_t c, ETrackedDeviceProperty p)
{
	PropertyWrite_t w = {}; w.prop = p; w.writeType = PropertyWrite_Erase;
	g_props->WritePropertyBatch(c, &w, 1);
}
#endif // Q2HMD_EXPERIMENTAL_ROOM_CALIBRATION

// PollWorn: more than 0.12 degrees, or 2 mm, within a second is a head (half angle squared; metres squared).  Measured on a
// table with a game loading: 6.8e-8 and 1.2e-6
#define WORN_TURN2 1.1e-6
#define WORN_MOVE2 4.0e-6
class Q2Hmd : public ITrackedDeviceServerDriver {
public:
	uint32_t id = k_unTrackedDeviceIndexInvalid;
	PropertyContainerHandle_t cont = 0; int ipd_mm = 63;
	// desk-386: the refresh rate SteamVR plans its frames for = the panel's MEASURED rate (q2blit publishes the refresh
	// period in /dev/shm/q2warp's header, u32 [10] ns), not the nominal Q2VR_HZ.  The "72 Hz" mode really refreshes every
	// 13.830 ms (72.31 Hz); told 72, SteamVR delivered 71.8 frames a second and the panel showed one frame twice about
	// every 2 s (a hitch while the head turns).  Same idea as Quest1-SteamOS (nicolas-riera: its panels run at 71.82 Hz).
	// Checked about twice a second (RunFrame); Q2VR_MEASUREDHZ=0 keeps the nominal rate.
	// desk-408: OFF by default.  The kernel's vblank timestamps (tools/q2vblank.py) show the panel at exactly its nominal
	// rate (90 Hz mode 90.0013, 72 Hz mode 72.00 by its 6145 lines); q2blit's period estimate read 72.3-72.7 and drifts,
	// so SteamVR (and the layer's vsync grid) ran on a wrong clock.  Q2VR_MEASUREDHZ=1 brings the estimate back.
	float hz_now = 0;
	void PollHz()
	{
		static volatile uint32_t *hd; static int tries;
		if (!cont || !envi("Q2VR_MEASUREDHZ", 0)) return;
		if (!hd) {
			if (tries++ % 5) return;
			int fd = open("/dev/shm/q2warp", 0); if (fd < 0) return;
			void *m = mmap(0, 4096, 1 /*PROT_READ*/, 1 /*MAP_SHARED*/, fd, 0); close(fd);
			if (m == (void *)-1) return;
			hd = (volatile uint32_t *)m;
		}
		uint32_t P = hd[10];
		if (P < 5000000 || P > 20000000) return;
		double nom = 1e9 / (double)envi("Q2VR_HZ", 72);
		int mult = (int)((nom + P / 2) / P); if (mult < 1) mult = 1;   // ticks every Nth refresh (e.g. 45 Hz on a 90 Hz panel)
		float hz = (float)(1e9 / ((double)P * mult));
		// desk-402: only a real change (72 <-> 90 Hz mode), not the measurement drifting by 0.01 Hz: every update makes
		// SteamVR redo its frame timing, and after VRChat it stayed at half rate (22.2 ms frames) while the value drifted.
		if (hz_now != 0 && (hz - hz_now < 0.5f && hz_now - hz < 0.5f)) return;
		if (hz < 30 || hz > 150) return;
		setVal<float>(cont, Prop_DisplayFrequency_Float, hz, k_unFloatPropertyTag);
		Log("q2hmd: display frequency %.3f Hz (measured panel refresh %.3f ms%s)\n", hz, P / 1e6, mult > 1 ? ", every Nth" : "");
		hz_now = hz;
	}
	void PollIpd()
	{
		int mm = ipd_file();
		if (!mm || mm == ipd_mm || !cont) return;
		ipd_mm = mm; setVal<float>(cont, Prop_UserIpdMeters_Float, mm / 1000.0f, k_unFloatPropertyTag);
		Log("q2hmd: eye separation now %d mm\n", mm);
	}
	Q2Display disp;
	// desk-441: PC VR (only with /var/lib/q2/pcvr).  Valve's vrlink client reads the play area from this SteamVR and sends it to
	// the PC, and SteamVR on the PC doesn't activate the headset before it has one ("Re-requesting static props: ... chaperone:
	// 0", then the client gives up after 15 s).  Without a universe id there is none.  The area is a plain 4 x 4 m box around the
	// tracking origin, floor at 0 - NOT a boundary of the real room.
	void pcvr_props(PropertyContainerHandle_t c)
	{
		int fd = open("/var/lib/q2/pcvr", 0); if (fd < 0) return;
		close(fd); pcvr = true;
		setVal<float>(c, Prop_DisplayAvailableFrameRates_Float_Array, (float)envi("Q2VR_HZ", 72), k_unFloatPropertyTag);
		setVal<uint64_t>(c, Prop_CurrentUniverseId_Uint64, 440, k_unUint64PropertyTag);
		setStr(c, Prop_DriverProvidedChaperoneJson_String,
			"{\"jsonid\":\"chaperone_info\",\"version\":5,\"universes\":[{\"universeID\":\"440\",\"time\":\"Sun Dec 27 12:00:00 2026\","
			"\"play_area\":[2.0,2.0],\"standing\":{\"translation\":[0.0,0.0,0.0],\"yaw\":0.0},"
			"\"seated\":{\"translation\":[0.0,1.6,0.0],\"yaw\":0.0},\"collision_bounds\":["
			"[[-2.0,0.0,-2.0],[-2.0,2.43,-2.0],[-2.0,2.43,2.0],[-2.0,0.0,2.0]],[[-2.0,0.0,2.0],[-2.0,2.43,2.0],[2.0,2.43,2.0],[2.0,0.0,2.0]],"
			"[[2.0,0.0,2.0],[2.0,2.43,2.0],[2.0,2.43,-2.0],[2.0,0.0,-2.0]],[[2.0,0.0,-2.0],[2.0,2.43,-2.0],[-2.0,2.43,-2.0],[-2.0,0.0,-2.0]]]}]}");
		Log("q2hmd: PC VR setting on: play area for streaming set\n");
	}
	// desk-455: the "Quest 2" page in SteamVR's settings (q2vrtest puts it there; the section driver_q2hmd).
	// Play area: walls around (x, z).  They know nothing of the real room.  SteamVR reads them again when the universe id changes.
	bool pcvr = false; int area = 0, hz = 0, polls = 0, again = 0, batt = -1; bool hz_set = false, style_set = false; char style[8] = "", said[96] = "";
	static int cfg(const char *key) { EVRSettingsError e = VRSettingsError_None; int v = g_set ? g_set->GetInt32("driver_q2hmd", key, &e) : 0; return e ? 0 : v; }
	void PlayArea(int m, double x, double z)
	{
		static char j[900]; unsigned long id = 1000 + mono_ns() / 1000000;
		double r = m > 0 ? m / 2.0 : 10, a = x - r, b = x + r, c = z - r, d = z + r, p = m > 0 ? m : 1;   // off = walls 10 m away
		snprintf(j, sizeof j, "{\"jsonid\":\"chaperone_info\",\"version\":5,\"universes\":[{\"universeID\":\"%lu\",\"time\":\"Tue Dec 29 12:00:00 2026\","
			"\"play_area\":[%.1f,%.1f],\"standing\":{\"translation\":[0.0,0.0,0.0],\"yaw\":0.0},\"seated\":{\"translation\":[0.0,1.6,0.0],\"yaw\":0.0},\"collision_bounds\":["
			"[[%.2f,0.0,%.2f],[%.2f,2.43,%.2f],[%.2f,2.43,%.2f],[%.2f,0.0,%.2f]],[[%.2f,0.0,%.2f],[%.2f,2.43,%.2f],[%.2f,2.43,%.2f],[%.2f,0.0,%.2f]],"
			"[[%.2f,0.0,%.2f],[%.2f,2.43,%.2f],[%.2f,2.43,%.2f],[%.2f,0.0,%.2f]],[[%.2f,0.0,%.2f],[%.2f,2.43,%.2f],[%.2f,2.43,%.2f],[%.2f,0.0,%.2f]]]}]}", id, p, p,
			a, c, a, c, a, d, a, d, a, d, a, d, b, d, b, d, b, d, b, d, b, c, b, c, b, c, b, c, a, c, a, c);
		setStr(cont, Prop_DriverProvidedChaperoneJson_String, j);
		setVal<uint64_t>(cont, Prop_CurrentUniverseId_Uint64, id, k_unUint64PropertyTag);
		Log("q2hmd: play area %d m around %.2f, %.2f\n", m, x, z);
	}
	// Quest 3: the boundary that was drawn in the headset (/opt/q3s/room): "width depth x z x z ..." in mm, as SteamVR's raw space has it
	char drawn[700] = "";
	void PollArea()
	{
		char b[700]; int fd = open("/dev/shm/q3area", 0); long n = fd >= 0 ? read(fd, b, sizeof b - 1) : 0; if (fd >= 0) close(fd);
		if (n < 8 || b[n - 1] != '\n') return;
		b[n] = 0; if (!strcmp(b, drawn)) return;
		double v[2 + 64]; int k = 0;
		for (const char *s = b; *s && k < 66;) {
			while (*s == ' ' || *s == '\n') s++;
			if (!*s) break;
			int sg = 1, d = 0; if (*s == '-') { sg = -1; s++; }
			if (*s < '0' || *s > '9') return;
			while (*s >= '0' && *s <= '9' && d < 1000000) d = d * 10 + (*s++ - '0');
			v[k++] = sg * d / 1000.0;
		}
		int c = (k - 2) / 2; if (c < 3 || k % 2) return;
		snprintf(drawn, sizeof drawn, "%s", b);
		static char j[6000]; unsigned long id = 1000 + mono_ns() / 1000000;
		int l = snprintf(j, sizeof j, "{\"jsonid\":\"chaperone_info\",\"version\":5,\"universes\":[{\"universeID\":\"%lu\",\"time\":\"Tue Dec 29 12:00:00 2026\","
			"\"play_area\":[%.2f,%.2f],\"standing\":{\"translation\":[0.0,0.0,0.0],\"yaw\":0.0},\"seated\":{\"translation\":[0.0,1.6,0.0],\"yaw\":0.0},\"collision_bounds\":[", id, v[0], v[1]);
		for (int i = 0; i < c && l < (int)sizeof j - 200; i++) {
			double x = v[2 + 2 * i], z = v[3 + 2 * i], x2 = v[2 + 2 * ((i + 1) % c)], z2 = v[3 + 2 * ((i + 1) % c)];
			l += snprintf(j + l, sizeof j - l, "%s[[%.2f,0.0,%.2f],[%.2f,2.43,%.2f],[%.2f,2.43,%.2f],[%.2f,0.0,%.2f]]", i ? "," : "", x, z, x, z, x2, z2, x2, z2);
		}
		snprintf(j + l, sizeof j - l, "]}]}");
		setStr(cont, Prop_DriverProvidedChaperoneJson_String, j);
		setVal<uint64_t>(cont, Prop_CurrentUniverseId_Uint64, id, k_unUint64PropertyTag);
		Log("q2hmd: boundary with %d corners\n", c);
	}
	static int numfile(const char *path)
	{
		char b[16]; int fd = open(path, 0); long n = fd >= 0 ? read(fd, b, sizeof b - 1) : 0; if (fd >= 0) close(fd);
		if (n < 1 || b[0] < '0' || b[0] > '9') return -1;
		b[n] = 0; int v = 0; for (const char *s = b; *s >= '0' && *s <= '9'; s++) v = v * 10 + (*s - '0'); return v;
	}
	static void ask(const char *lines)   // the same file as from the Quest-style menu; settings.py (root) checks what is in it
	{
		int fd = open("/run/user/1000/q2-set.vr", 01 | 0100 | 01000 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0600); long n = 0; while (lines[n]) n++;
		bool ok = fd >= 0 && write(fd, lines, n) == n; if (fd >= 0) close(fd);
		if (!ok || rename("/run/user/1000/q2-set.vr", "/run/user/1000/q2-set")) Log("q2hmd: settings page: could not pass on the choice\n");
	}
	void PollPage()   // about twice a second
	{
		if (!g_set || !cont) return;
		char st[8] = "", b[96]; EVRSettingsError e = VRSettingsError_None; g_set->GetString("driver_q2hmd", "menuStyle", st, sizeof st, &e);
		int h = cfg("refreshRate"), m = cfg("playArea");
		if (!polls++) { hz = h; for (int i = 0; i < 8; i++) style[i] = st[i]; }
		if (h != hz || strcmp(st, style)) {
			hz_set |= h != hz; style_set |= strcmp(st, style) != 0; hz = h; for (int i = 0; i < 8; i++) style[i] = st[i];
			char l1[24] = "", l2[24] = ""; if (hz_set) snprintf(l1, sizeof l1, "vrhz %d\n", hz); if (style_set) snprintf(l2, sizeof l2, "uistyle %s\n", style);
			snprintf(b, sizeof b, "%s%s", l1, l2); ask(b); Log("q2hmd: for the next start: %d Hz, menu %s\n", hz, style);
		}
		if (cfg("restartNow")) { g_set->SetInt32("driver_q2hmd", "restartNow", 0, &e); again = 3; }   // a moment later: the choices are saved first
		if (again && !--again) ask("restart now\n");
		if (!pcvr && (m != area || (m > 0 && polls == 25))) { DriverPose_t p = GetPose(); area = m; PlayArea(m, p.vecPosition[0], p.vecPosition[2]); }
		if (QUEST3 && !pcvr && !area) PollArea();
		if (polls % 20 != 5) return;   // about every 10 s: the battery, also for SteamVR's own battery sign
		int cap = numfile("/sys/class/power_supply/bq27z561-0/capacity"), t = numfile("/sys/class/power_supply/battery/temp"); char s = 0;
		if (cap < 0) cap = numfile("/sys/class/power_supply/battery/capacity");
		if (cap < 0) return;
		int fd = open("/sys/class/power_supply/battery/status", 0); if (fd >= 0) { if (read(fd, &s, 1) != 1) s = 0; close(fd); }
		bool chg = s == 'C' || s == 'F'; int now = cap * 2 + chg;
		if (now != batt) {
			batt = now;
			setVal<bool>(cont, Prop_DeviceProvidesBatteryStatus_Bool, true, k_unBoolPropertyTag); setVal<bool>(cont, Prop_DeviceIsCharging_Bool, chg, k_unBoolPropertyTag);
			setVal<float>(cont, Prop_DeviceBatteryPercentage_Float, cap / 100.0f, k_unFloatPropertyTag);
		}
		int n = snprintf(b, sizeof b, "Battery %d %%%s", cap, chg ? ", charging" : ""); if (t >= 0) n += snprintf(b + n, sizeof b - n, ", %d \xc2\xb0""C", t / 10);
		snprintf(b + n, sizeof b - n, ", running at %d Hz", envi("Q2VR_HZ", 72));
		if (strcmp(b, said)) { snprintf(said, sizeof said, "%s", b); g_set->SetString("driver_q2hmd", "status", b, &e); }
	}
#if Q2HMD_EXPERIMENTAL_ROOM_CALIBRATION
	bool room_have_prop = false; char room_json[4096] = { 0 }; char room_reason[200] = { 0 };
	uint64_t room_pub_token = 0; uint32_t room_pub_epoch = 0; int room_pub_src = -1;
	void RoomInit()
	{
		room_have_prop = false; room_json[0] = 0; room_reason[0] = 0;
		room_pub_token = 0; room_pub_epoch = 0; room_pub_src = -1;
		RoomPoll();
	}
	// Called at Activate and every 10 RunFrame ticks: publish the current-session calibration token (rotates with the
	// tracking frame), then apply only a valid calibration bound to that exact token, or remove the property and
	// leave SteamVR's own room setup available (explicitly logged as uncalibrated).
	void RoomPoll()
	{
		if (!cont || !g_props) return;
		int src; uint32_t ep;
		{ Lock lk(&g_poselock); src = g_track_source; ep = g_track_epoch; }
		if (!g_room_seeded) {
			g_room_seeded = true;
			g_room_seed = room_mix64((uint64_t)mono_ns() ^ 0x6a09e667f3bcc909ull);
			if (!g_room_seed) g_room_seed = 0xbb67ae8584caa73bull;
		}
		uint64_t token = room_mix64(g_room_seed ^ ((uint64_t)ep * 0x9e3779b97f4a7c15ull));
		char tokstr[17]; room_hex16(token, tokstr);
		if (src != room_pub_src || ep != room_pub_epoch || token != room_pub_token) {
			if (room_session_publish(token, src, ep)) { room_pub_src = src; room_pub_epoch = ep; room_pub_token = token; }
		}
		char reason[200]; bool calibrated = false; char newjson[4096]; newjson[0] = 0;
		if (src != 1) {
			snprintf(reason, sizeof reason, "uncalibrated: %s; SteamVR room setup left available",
			         src == 0 ? "no tracking pose yet" : "3DoF fallback tracking has no positional room frame");
		} else {
			static char fbuf[2048]; int flen = 0;
			int rr = room_read_file(k_room_calib_path, fbuf, sizeof fbuf, &flen);
			if (rr < 0) {
				snprintf(reason, sizeof reason, "uncalibrated: %s; SteamVR room setup left available",
				         rr == -2 ? "invalid calibration (file too large)" : "no current-session calibration at /dev/shm/q2room");
			} else {
				Q2RoomCalib cb; const char *why = "";
				if (!room_parse_calib(fbuf, flen, &cb, &why)) {
					snprintf(reason, sizeof reason, "uncalibrated: invalid calibration (%s); SteamVR room setup left available", why);
				} else if (!room_validate_calib(&cb, &why)) {
					snprintf(reason, sizeof reason, "uncalibrated: invalid calibration geometry (%s); SteamVR room setup left available", why);
				} else if (strcmp(cb.session, tokstr)) {
					snprintf(reason, sizeof reason, "uncalibrated: stale calibration session (tracking origin changed or wrong session); SteamVR room setup left available");
				} else if (!room_build_json(&cb, newjson, sizeof newjson, &why)) {
					snprintf(reason, sizeof reason, "uncalibrated: invalid calibration geometry (%s); SteamVR room setup left available", why);
				} else {
					calibrated = true;
					snprintf(reason, sizeof reason, "calibrated session %s: SteamVR Chaperone bounds %.2f x %.2f m, centre %.2f %.2f, yaw %.1f deg, floor %.2f m, height %.2f m (not Meta Guardian)",
					         tokstr, cb.width, cb.depth, cb.cx, cb.cz, cb.yaw_deg, cb.floor_y, cb.height);
				}
			}
		}
		if (calibrated) {
			bool changed = !room_have_prop || strcmp(room_json, newjson);
			if (changed) {
				setVal<uint64_t>(cont, Prop_CurrentUniverseId_Uint64, 440, k_unUint64PropertyTag);
				setStr(cont, Prop_DriverProvidedChaperoneJson_String, newjson);
				int n = 0; while (newjson[n] && n < (int)sizeof room_json - 1) { room_json[n] = newjson[n]; n++; }
				room_json[n] = 0; room_have_prop = true;
			}
		} else if (room_have_prop) {
			eraseVal(cont, Prop_DriverProvidedChaperoneJson_String);
			eraseVal(cont, Prop_CurrentUniverseId_Uint64);
			room_have_prop = false; room_json[0] = 0;
		}
		if (strcmp(room_reason, reason)) {
			int n = 0; while (reason[n] && n < (int)sizeof room_reason - 1) { room_reason[n] = reason[n]; n++; }
			room_reason[n] = 0;
			Log("q2hmd: room calibration: %s\n", reason);
		}
	}
#endif
	// Is the headset worn?  Without an answer SteamVR takes a head held still for a few seconds as "nobody there": games lost
	// their focus, and with it the controllers.  A worn head always sways a little: worn = moved in the last 60 s.
	// Q2VR_WORN=0: not reported, as before.
	VRInputComponentHandle_t prox = 0; double wq[4] = {}, wp[3] = {}, wmax = 0, wmaxp = 0; long wmoved = 0; int wsaid = -1, wn = 0;
	void WornInit(PropertyContainerHandle_t c)
	{
		if (!envi("Q2VR_WORN", 1)) return;
		setVal<bool>(c, Prop_ContainsProximitySensor_Bool, true, k_unBoolPropertyTag);
		int e = g_input->CreateBooleanComponent(c, "/proximity", &prox);
		if (e) { prox = 0; Log("q2hmd: worn: component error %d\n", e); }
		wmoved = mono_ns();
	}
	void PollWorn()   // about once a second
	{
		if (!prox) return;
		DriverPose_t p = GetPose(); long now = mono_ns();
		double q[4] = { p.qRotation.w, p.qRotation.x, p.qRotation.y, p.qRotation.z }, dq = 0, dp = 0;
		// squared: |q - r|^2 = (half the angle)^2 for small turns; the sign of a quaternion is free
		double dot = q[0] * wq[0] + q[1] * wq[1] + q[2] * wq[2] + q[3] * wq[3], sg = dot < 0 ? -1 : 1;
		for (int i = 0; i < 4; i++) { double d = q[i] - sg * wq[i]; dq += d * d; wq[i] = q[i]; }
		for (int i = 0; i < 3; i++) { double d = p.vecPosition[i] - wp[i]; dp += d * d; wp[i] = p.vecPosition[i]; }
		if (dq > WORN_TURN2 || dp > WORN_MOVE2) wmoved = now;
		if (dq > wmax) wmax = dq; if (dp > wmaxp) wmaxp = dp;
		int worn = now - wmoved < 60000000000L;
		g_input->UpdateBooleanComponent(prox, worn, 0);
		if (worn != wsaid) { wsaid = worn; Log("q2hmd: %s\n", worn ? "worn" : "not worn (still for 60 s)"); }
		if (++wn % 20 == 0) { Log("q2hmd: worn: largest change in 1 s of the last 20: turn^2 %.3g, move^2 %.3g m\n", wmax, wmaxp); wmax = wmaxp = 0; }
	}
	EVRInitError Activate(uint32_t unObjectId) override
	{
		id = unObjectId;
		PropertyContainerHandle_t c = g_props->TrackedDeviceToPropertyContainer(id);
		setStr(c, Prop_ModelNumber_String, "Quest 2 (SteamOS)");
		setStr(c, Prop_ManufacturerName_String, "q2port");
		setStr(c, Prop_TrackingSystemName_String, "q2hmd");
		setStr(c, Prop_RenderModelName_String, "generic_hmd");
		setVal<float>(c, Prop_DisplayFrequency_Float, (float)envi("Q2VR_HZ", 72), k_unFloatPropertyTag);
		// eye separation from the IPD slider position (Meta: 1 = 58 mm, 2 = 63 mm, 3 = 68 mm)
		cont = c;
		float ipd = QUEST3 ? envi("Q2VR_Q3_IPD", 630) / 10000.0f : IPDPOS == 1 ? 0.058f : IPDPOS == 3 ? 0.068f : 0.063f; int mm = ipd_file();   // Quest 3: tenths of a mm, from the lens sensor
		if (mm) ipd = mm / 1000.0f;
		setVal<float>(c, Prop_UserIpdMeters_Float, ipd, k_unFloatPropertyTag); ipd_mm = (int)(ipd * 1000 + 0.5f);
		Log("q2hmd: eyes: IPD %d mm (slider position %d), left eye on the %s half of the panel\n", ipd_mm, IPDPOS, envi("Q2VR_EYESWAP", 0) ? "lower" : "upper");
		setVal<float>(c, Prop_UserHeadToEyeDepthMeters_Float, 0.0f, k_unFloatPropertyTag);
		setVal<float>(c, Prop_SecondsFromVsyncToPhotons_Float, envi("Q2VR_PHOTON_MS", 16) / 1000.0f, k_unFloatPropertyTag);   // vsync -> copy -> panel scan
		// desk-389: SteamVR's lens mesh 193x193 instead of its default 49x49 (from Reframed VR: the default mesh misplaced its
		// lens model by up to 7 render pixels, 193 keeps every sample under half a pixel).  OFF by default: on this
		// headset 193 cost ~0.9 ms of compositor GPU a frame (q2laserbench, Aurora floor 12.6 -> 11.7 ms, drops 11-13 -> 0-3 in
		// 30 s).  Q2VR_MESHRES=N sets N x N; 0 (default) = SteamVR's own 49 x 49.
		{ int mr = envi("Q2VR_MESHRES", 0); if (mr > 0) setVal<int32_t>(c, Prop_DistortionMeshResolution_Int32, mr, k_unInt32PropertyTag); }
		setVal<bool>(c, Prop_IsOnDesktop_Bool, disp.IsDisplayOnDesktop(), k_unBoolPropertyTag);
		setVal<bool>(c, Prop_DisplayDebugMode_Bool, envi("Q2VR_DEBUGMODE", 0) != 0, k_unBoolPropertyTag);
		setVal<int32_t>(c, Prop_EdidVendorID_Int32, 0xD222, k_unInt32PropertyTag);   // "VLV": first entry of SteamVR's direct-mode list
		setVal<int32_t>(c, Prop_EdidProductID_Int32, 0xAA01, k_unInt32PropertyTag);
		pcvr_props(c); WornInit(c);
		if (!pcvr && (area = cfg("playArea")) > 0) PlayArea(area, 0, 0);
#if Q2HMD_EXPERIMENTAL_ROOM_CALIBRATION
		RoomInit();
#endif
		static q2thread th; pthread_create(&th, 0, pose_thread, this);
		Log("q2hmd: activated id %u, display %ux%u, on desktop %d\n", id, DW, DH, (int)disp.IsDisplayOnDesktop());
		return VRInitError_None;
	}
	void Deactivate() override { id = k_unTrackedDeviceIndexInvalid; }
	static void *pose_thread(void *a)
	{
		Q2Hmd *h = (Q2Hmd *)a;
		// real-time (vrserver runs with rtprio 95), below q2metapose, q2kmsd and the compositor: Steam's load delayed poses
		int off = open("/var/lib/q2/noposert", 0); if (off >= 0) close(off);
		q2sched sp = { 50 };
		if (off < 0) Log("q2hmd: pose thread %s\n", sched_setscheduler(0, 1 /*SCHED_FIFO*/, &sp) == 0 ? "real-time, priority 50" : "at normal priority (real-time refused)");
		const long period = 2000000, yield_ns = 50000; long next = mono_ns();      // 500 Hz on a fixed grid (2 ms + the work before)
		bool late = false;
		while (h->id != k_unTrackedDeviceIndexInvalid) {
			DriverPose_t p = h->GetPose();
			g_host->TrackedDevicePoseUpdated(h->id, p, sizeof p);
			if (g_ctldev[0] || g_ctldev[1]) {
				double qh[4] = { p.qRotation.w, p.qRotation.x, p.qRotation.y, p.qRotation.z };
				double hp[3] = { p.vecPosition[0], p.vecPosition[1], p.vecPosition[2] };
				for (int s = 0; s < 2; s++) if (g_ctldev[s]) g_ctldev[s]->Update(qh, hp);
			}
			next += period; long now = mono_ns();
			if (next <= now) {                                  // late: start the grid again from now; the overdue pose goes out at once, no burst
				if (late) { q2ts ts = { 0, yield_ns }; nanosleep(&ts, 0); now = mono_ns(); }   // sustained: bounded yield, or a full-rate real-time loop starves the rest
				next = now; late = true;
			} else { q2ts ts = { 0, next - now }; nanosleep(&ts, 0); late = false; }
		}
		return 0;
	}
	void EnterStandby() override {}
	void *GetComponent(const char *name) override
	{
		Log("q2hmd: GetComponent(%s)\n", name);
		if (!strcmp(name, IVRDisplayComponent_Version)) return &disp;
		return nullptr;
	}
	void DebugRequest(const char *, char *buf, uint32_t n) override { if (n) buf[0] = 0; }
	DriverPose_t GetPose() override
	{
		DriverPose_t p = {};
		p.poseIsValid = true; p.result = TrackingResult_Running_OK; p.deviceIsConnected = true;
		p.qWorldFromDriverRotation.w = 1; p.qDriverFromHeadRotation.w = 1; p.qRotation.w = 1;
		Lock lk(&g_poselock);
		p.vecPosition[1] = 1.6; p.willDriftInYaw = true;     // 3DoF IMU, no magnetometer
		double o[8];
		if (read_pose(o)) {
			orient_rate(o);   // desk-388: the turn rate from the orientation itself
			angacc_note(o);   // desk-385 (off by default)
			double w = o[0], x = o[1], y = o[2], z = o[3];
			double hq[4]; bool held = tw_held(o, hq);   // desk-368: timewarp - the tick's rotation, no angular velocity
			if (held) { w = hq[0]; x = hq[1]; y = hq[2]; z = hq[3]; }
			if (QUEST3) guess_check(o);
			p.qRotation.w = w; p.qRotation.x = x; p.qRotation.y = y; p.qRotation.z = z;
			// desk-357: the pose is as of o[4] (writer's CLOCK_MONOTONIC time), 0.5-5 ms before this call, a different
			// amount every time.  Tell SteamVR, so it predicts from the pose's real time (with the velocities below)
			// instead of treating it as "now": rotation jittered by up to ~1.5 deg in fast turns.
			{
				q2ts n; clock_gettime(1 /*CLOCK_MONOTONIC*/, &n);
				double age = (n.tv_sec + n.tv_nsec * 1e-9) - o[4];
				static int pto = envi("Q2VR_POSEAGE", 1);
				if (pto && age > 0 && age < 0.1) p.poseTimeOffset = -age - g_ahead;
			}
			// angular velocity (head frame, as q2pose has it) so SteamVR can predict ahead
			double ps = g_pred_pct / 100.0;   // desk-389
			const double q4[4] = { w, x, y, z }; const int local = g_vel_local;
			double wl[3] = { held ? 0 : o[5] * ps, held ? 0 : o[6] * ps, held ? 0 : o[7] * ps }, wv[3];
			if (local) for (int i = 0; i < 3; i++) wv[i] = wl[i]; else qrot(q4, wl, wv);
			for (int i = 0; i < 3; i++) p.vecAngularVelocity[i] = wv[i] == wv[i] && wv[i] > -100 && wv[i] < 100 ? wv[i] : 0;
			// desk-385: angular acceleration (same axes as the velocity); not with the held timewarp pose
			if (!held && angacc_mode()) {
				double aw[3]; if (local) for (int i = 0; i < 3; i++) aw[i] = g_aacc[i]; else qrot(q4, g_aacc, aw);
				if (angacc_mode() == 2) {   // folded in: the mean rate over the prediction (photon time + pose age)
					static double T = envi("Q2VR_PHOTON_MS", 16) * 1e-3;
					double hT = 0.5 * (T - p.poseTimeOffset);
					for (int i = 0; i < 3; i++) p.vecAngularVelocity[i] += aw[i] * hT;
				} else for (int i = 0; i < 3; i++) p.vecAngularAcceleration[i] = aw[i];
			}
			// neck model (Oculus SDK defaults, as in nicolas-riera/quest1-steamos): the eyes sit 7.5 cm above and
			// 8.05 cm in front of the neck pivot, so turning the head also moves them a little. Q2VR_NECK=0 turns it off.
			static int neck = envi("Q2VR_NECK", 1);
			static bool said; static double held_at[3]; static bool held_ok;
			if (g_meta_ok) {
				// Meta's tracker: real 6DoF position (already the head position - no neck model)
				p.vecPosition[0] = g_meta_pos[0]; p.vecPosition[1] = g_meta_pos[1]; p.vecPosition[2] = g_meta_pos[2];
				p.willDriftInYaw = false; held_ok = QUEST3; for (int i = 0; i < 3; i++) held_at[i] = g_meta_pos[i];
				// desk-248: linear velocity too, so SteamVR predicts position (not only rotation) to the photon time
				for (int i = 0; i < 3; i++) { double v = g_meta_vel[i]; p.vecVelocity[i] = (v == v && v > -20 && v < 20) ? v : 0; }
				if (QUEST3 && held && g_place_ok) for (int i = 0; i < 3; i++) { p.vecPosition[i] = g_place[i]; p.vecVelocity[i] = 0; }
				if (!said) { said = true; Log("q2hmd: 6DoF head tracking from Meta's tracker\n"); }
				// every 10 s: how old the Meta pose was when SteamVR got it (ms)
				static double amax, asum; static long an; static int cnt;
				double a = g_meta_age * 1000; asum += a; an++; if (a > amax) amax = a;
				if (++cnt >= 5000) { Log("q2hmd: Meta pose age avg %.2f ms, max %.2f ms\n", asum / an, amax); cnt = 0; amax = asum = 0; an = 0; }
			} else if (held_ok) {   // Quest 3: the tracker has a gap or starts again: stay where the head was, a jump to the middle of the room is worse
				for (int i = 0; i < 3; i++) p.vecPosition[i] = held_at[i];
			} else if (neck) {
				const double n[3] = { 0, 0.075, -0.0805 };
				double ux = 2 * (y * n[2] - z * n[1]), uy = 2 * (z * n[0] - x * n[2]), uz = 2 * (x * n[1] - y * n[0]);
				p.vecPosition[0] += ux * w + (y * uz - z * uy);
				p.vecPosition[1] += uy * w + (z * ux - x * uz);
				p.vecPosition[2] += uz * w + (x * uy - y * ux);
			}
		}
		return p;
	}
};

class Q2Provider : public IServerTrackedDeviceProvider {
public:
	Q2Hmd *hmd = nullptr;
	int frames = 0; bool ctl_added = false;
	EVRInitError Init(IVRDriverContext *ctx) override
	{
		EVRInitError e = VRInitError_None;
		g_log = (IVRDriverLog *)ctx->GetGenericInterface(IVRDriverLog_Version, &e);
		g_host = (IVRServerDriverHost *)ctx->GetGenericInterface(IVRServerDriverHost_Version, &e);
		g_props = (IVRProperties *)ctx->GetGenericInterface(IVRProperties_Version, &e);
		g_input = (IVRDriverInput *)ctx->GetGenericInterface(IVRDriverInput_Version, &e);
		g_set = (IVRSettings *)ctx->GetGenericInterface(IVRSettings_Version, &e);
		if (!g_host || !g_props) return VRInitError_Init_InterfaceNotFound;
		TMAX = envi("Q2VR_TMAX", 240) / 100.0f; TPROJ = envi("Q2VR_TPROJ", 130) / 100.0f; DCTR = (float)envi("Q2VR_DCTR", 0);
		OLDLENS = envi("Q2VR_OLDLENS", 0); DW = (uint32_t)envi("Q2VR_DISPLAY_W", 1920); DH = (uint32_t)envi("Q2VR_DISPLAY_H", 3664); set_ipdpos(envi("Q2VR_IPDPOS", 2));   // desk-161: DW/DH smaller than the panel when the display engine scales up
		{   // fine lens-centre adjustment, 0.1 mm steps toward the nose (Ctrl+Alt+; / Ctrl+Alt+'), signed
			const char *v = getenv("Q2VR_LENSADJ"); int sg = 1, n = 0;
			if (v && *v == '-') { sg = -1; v++; }
			while (v && *v >= '0' && *v <= '9') n = n * 10 + (*v++ - '0');
			LENS_IN += sg * n * 0.0001f;
			if (n) Log("q2hmd: lens centre adjusted %+.1f mm toward the nose\n", sg * n * 0.1f);
		}
		Log("q2hmd: lens model %s, IPD slider position %d: FOV inner %.3f outer %.3f up %.3f down %.3f (tan), lens %.1f mm in\n",
		    QUEST3 ? "Meta Quest 3" : OLDLENS ? "old" : "Meta Quest 2", IPDPOS, T_IN, T_OUT, T_UP, T_DN, LENS_IN * 1000);
		Log("q2hmd: Init (host %p props %p)\n", (void *)g_host, (void *)g_props);
		hmd = new Q2Hmd();
		bool ok = g_host->TrackedDeviceAdded("Q2HMD-0001", TrackedDeviceClass_HMD, hmd);
		Log("q2hmd: TrackedDeviceAdded -> %d\n", (int)ok);
		// The controllers are added once Steam has set up its VR input (RunFrame): when they already exist while Steam connects, vrserver loads
		// Steam's controller bindings inside Steam's SetActionManifestPath call, which then takes 1.1 s on this CPU - over
		// Steam's 1 s limit, so Steam logs "Failed to initialize SteamVR Input" and its VR dashboard never opens (desk-116..120).
		return VRInitError_None;
	}
	void Cleanup() override { Log("q2hmd: Cleanup\n"); }
	const char *const *GetInterfaceVersions() override { return k_InterfaceVersions; }
	void RunFrame() override
	{
		VREvent_t ev;
		while (g_host->PollNextEvent(&ev, sizeof ev)) if (ev.eventType == VREvent_Input_HapticVibration) haptic(ev.data.hapticVibration);
		if (++frames % 900 == 1) Log("q2hmd: RunFrame %d\n", frames);
#if Q2HMD_EXPERIMENTAL_ROOM_CALIBRATION
		if (frames % 10 == 0 && hmd) hmd->RoomPoll();
#endif
		if (frames % 30 == 0 && hmd) { hmd->PollIpd(); hmd->PollHz(); hmd->PollPage(); pred_poll(); vel_poll(); }
		if (frames % 90 == 0 && hmd) hmd->PollWorn();
		// q2vrtest touches /dev/shm/q2ctl-go once vrserver has answered Steam's SetActionManifestPath (fallback: ~90 s)
		bool go = false;
		if (!ctl_added && frames % 25 == 0) { int fd = open("/dev/shm/q2ctl-go", 0); if (fd >= 0) { close(fd); go = true; } else if (frames > 1200) go = true; /* desk-217: 90 s -> ~15 s */ }
		if (!ctl_added && go && envi("Q2VR_CTL", 1)) {
			ctl_added = true;
			for (int s = 0; s < 2; s++) {
				Q2Ctl *d = new Q2Ctl(s);
				bool ok2 = g_host->TrackedDeviceAdded(s ? "Q2CTL-RIGHT" : "Q2CTL-LEFT", TrackedDeviceClass_Controller, d);
				g_ctldev[s] = d;
				Log("q2hmd: %s controller added -> %d\n", s ? "right" : "left", (int)ok2);
			}
		}
	}
	bool ShouldBlockStandbyMode() override { return false; }
	void EnterStandby() override {}
	void LeaveStandby() override {}
};

static Q2Provider g_provider;

extern "C" __attribute__((visibility("default"))) void *HmdDriverFactory(const char *iface, int *rc)
{
	if (!strcmp(iface, IServerTrackedDeviceProvider_Version)) return &g_provider;
	if (rc) *rc = VRInitError_Init_InterfaceNotFound;
	return nullptr;
}
