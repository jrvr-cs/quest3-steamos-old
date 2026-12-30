// q2haptics (desk-455) - the controllers vibrate.  driver_q2hmd writes what SteamVR asks for into a pipe (here: stdin); this gives it to
// Meta's own tracking service through its client library ("simple" haptics: one strength per controller, 0 = stop).  The service talks
// to the controllers, as on Quest OS.  Nothing here pairs, updates or opens anything.  Started by q2haptics-run in the tracker's root.
// Usage: q2haptics <left controller id, hex> <right controller id, hex>
typedef unsigned long u64; typedef long i64;
void *dlopen(const char *, int); void *dlsym(void *, const char *); char *dlerror(void);
int dprintf(int, const char *, ...); long read(int, void *, unsigned long); void exit(int);
struct pollfd { int fd; short events, revents; }; int poll(struct pollfd *, unsigned long, int);
struct ts { i64 s, n; }; int clock_gettime(int, struct ts *);
struct msg { int hand; float amp; i64 until; };      // as in driver_q2hmd.cpp
struct ext { u64 flags, addr, size; int relro, fd; u64 off; void *ns; };   // android_dlextinfo
#define MS 1000000L
static i64 now(void) { struct ts t; clock_gettime(1 /*CLOCK_MONOTONIC*/, &t); return t.s * 1000 * MS + t.n; }
static u64 hex(const char *s) { u64 v = 0; for (; *s; s++) v = v << 4 | (*s <= '9' ? *s - '0' : (*s | 32) - 'a' + 10); return v; }

__attribute__((used)) int q2main(int argc, char **argv)
{
	if (argc < 3) { dprintf(1, "usage: q2haptics <left id> <right id>\n"); return 2; }
	void *nb = dlopen("libbinder_ndk.so", 2);
	if (!nb) { dprintf(1, "libbinder_ndk: %s\n", dlerror()); return 1; }
	((void (*)(unsigned))dlsym(nb, "ABinderProcess_setThreadPoolMaxThreadCount"))(1); ((void (*)(void))dlsym(nb, "ABinderProcess_startThreadPool"))();
	// the way Meta's trackinginterface_cli loads it: into the namespace that Android exports as "default"
	const char *lib = "libtrackingserviceclients.so"; void *h = 0;
	void *(*open_ext)(const char *, int, const struct ext *) = dlsym(0, "android_dlopen_ext"); void *(*space)(const char *) = dlsym(0, "__loader_android_get_exported_namespace");
	struct ext e = { .flags = 0x200 /*ANDROID_DLEXT_USE_NAMESPACE*/, .ns = space ? space("default") : 0 };
	if (open_ext && e.ns) h = open_ext(lib, 1, &e);
	if (!h) h = dlopen(lib, 1);
	void *(*create)(i64) = h ? dlsym(h, "createHapticsFbs") : 0; void **hap = create ? create(1) : 0;
	if (!hap) { dprintf(1, "%s: no vibration: %s\n", lib, h ? "createHapticsFbs(1) failed" : dlerror()); return 1; }
	int (*set)(void *, u64, float) = ((void **)hap[0])[0];
	u64 id[2] = { hex(argv[1]), hex(argv[2]) }; float amp[2] = { 0, 0 }; i64 until[2] = { 0, 0 }, sent[2] = { 0, 0 }; int on[2] = { 0, 0 }, said = 0;
	dprintf(1, "ready: left %016lx right %016lx\n", id[0], id[1]);
	for (;;) {
		i64 t = now(); int wait = 1000;
		for (int i = 0; i < 2; i++) if (on[i]) { i64 w = (until[i] - t) / MS + 1; if (w > 40) w = 40; if (w < wait) wait = w < 0 ? 0 : w; }
		struct pollfd p = { 0, 1 /*POLLIN*/, 0 }; struct msg m; int fresh = -1;
		if (poll(&p, 1, wait) > 0) {
			if (read(0, &m, sizeof m) != sizeof m) return 0;
			if (m.hand == 0 || m.hand == 1) { fresh = m.hand; amp[fresh] = m.amp > 1 ? 1 : m.amp > 0 ? m.amp : 0; until[fresh] = m.until; }
		}
		t = now();
		for (int i = 0; i < 2; i++) {
			int want = id[i] && amp[i] > 0 && until[i] > t, ok = 1;
			if (want && (!on[i] || i == fresh || t - sent[i] >= 40 * MS)) ok = set(hap, id[i], amp[i]) & 1, sent[i] = t, on[i] = 1;   // Meta's stops by itself unless it is repeated
			else if (!want && on[i]) ok = set(hap, id[i], 0) & 1, on[i] = 0;
			else continue;
			if (said < 1 + ok) { said = 1 + ok; dprintf(1, "%s controller: %s\n", i ? "right" : "left", ok ? "vibration sent" : "the tracking service did not take it (yet)"); }
		}
	}
}
#ifdef __aarch64__   // elsewhere: tools/test_newparts.py
__attribute__((naked, noreturn)) void _start(void) { __asm__ volatile("mov x29, #0\n" "mov x30, #0\n" "ldr x0, [sp]\n" "add x1, sp, #8\n" "bl q2main\n" "bl exit\n"); }
#endif
