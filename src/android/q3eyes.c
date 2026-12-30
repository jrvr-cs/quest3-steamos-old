#include <dlfcn.h>
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <time.h>
#include <unistd.h>

#define SLOTS 3
#define STEP 16
#define HEAD 4096
#define MAGIC 0x59453351
#define FASTEST 0.0315
#define SLOWEST 0.2
#define WORKERS 4

struct ptr { void *p; long more[3]; };
struct text { char size, s[23]; };
struct maybe { struct text t; long is_there; };
struct limit { long ns; int kind; };
struct list { size_t count; const char *first; };
struct call { char room[32]; void *f; };
struct vector { char *from, *to, *room; };
struct buffer { uint32_t slot, pad, w, h; uint16_t format, pad2; uint32_t layers; uint64_t usage; char middle[0x58 - 0x20]; void *hardware; void *owner; };
struct camera { uint32_t id, group; struct vector buffers, metadata; };
struct metadata { struct vector cameras; long rest[60]; };
struct plane { void *data; uint32_t pixel, row; };
struct planes { uint32_t count; struct plane plane[4]; };
struct map { uint32_t magic, w, h, gw, gh, source_w, source_h, id[2]; float at[]; };
struct head { uint32_t magic, w, h, slots; volatile uint32_t newest, count; volatile int32_t pid; uint32_t pad; volatile double time[SLOTS]; };
struct job { int eye, w, h, on; const uint8_t *y, *cb, *cr; uint32_t row, crow, cpixel; uint32_t *to; };

static struct metadata known;
static struct map *map;
static struct head *head;
static uint8_t *shared;
static int (*lock_planes)(void *, uint64_t, int, const void *, struct planes *);
static int (*lock_one)(void *, uint64_t, int, const void *, void **);
static int (*unlock)(void *, int *);
static void (*describe)(void *, uint32_t *);
static volatile int stop;
static int sets, total, shown, failed, copying, words;
static double last, busy, delay, slowest, between = FASTEST, usual;
static uint8_t *copy[2];
static size_t copy_size[2];
static struct job jobs[2];
static pthread_mutex_t mutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t begin = PTHREAD_COND_INITIALIZER, done = PTHREAD_COND_INITIALIZER;
static int waiting[WORKERS];

static struct text text(const char *s) { struct text t = { strlen(s) * 2 }; strncpy(t.s, s, 22); return t; }
static void nothing(void *f) { }
static void ended(int number) { stop = 1; }
static double seconds(int clock) { struct timespec t; clock_gettime(clock, &t); return t.tv_sec + t.tv_nsec * 1e-9; }

static void draw(const struct job *j, int part, int parts)
{
	const int w = map->w, h = map->h, gw = map->gw;
	const float *grid = map->at + (size_t)j->eye * gw * map->gh * 2;
	const float kx = 65536.0f * j->w / map->source_w, ky = 65536.0f * j->h / map->source_h;
	const int right = (j->w - 2) << 16, low = (j->h - 2) << 16;
	for (int y = h * part / parts; y < h * (part + 1) / parts; y++) {
		uint32_t *to = j->to + (size_t)y * w * 2 + j->eye * w;
		const float *up = grid + (size_t)(y / STEP) * gw * 2, *down = up + gw * 2, f = (y % STEP) / (float)STEP;
		for (int x = 0; x < w; x += STEP) {
			const float *p = up + x / STEP * 2, *q = down + x / STEP * 2;
			if (p[0] < 0 || p[2] < 0 || q[0] < 0 || q[2] < 0) {
				for (int i = 0; i < STEP; i++) to[x + i] = 0xff000000;
				continue;
			}
			float u0 = p[0] + (q[0] - p[0]) * f, u1 = p[2] + (q[2] - p[2]) * f, v0 = p[1] + (q[1] - p[1]) * f, v1 = p[3] + (q[3] - p[3]) * f;
			int u = u0 * kx, v = v0 * ky, du = (u1 - u0) * kx / STEP, dv = (v1 - v0) * ky / STEP;
			if (u < 0 || v < 0 || u + du * STEP < 0 || v + dv * STEP < 0 || u >= right || v >= low || u + du * STEP >= right || v + dv * STEP >= low) {
				for (int i = 0; i < STEP; i++) to[x + i] = 0xff000000;
				continue;
			}
			int light[STEP], blue[STEP] = { 0 }, red[STEP] = { 0 };
			for (int i = 0; i < STEP; i++, u += du, v += dv) {
				const int a = u >> 16, b = v >> 16;
				const uint8_t *s = j->y + (size_t)b * j->row + a;
				light[i] = s[0] + s[j->row + 1];
				if (i & 1 || !j->cb) continue;
				const size_t c = (size_t)(b >> 1) * j->crow + (a >> 1) * j->cpixel;
				blue[i] = blue[i + 1] = j->cb[c] - 128;
				red[i] = red[i + 1] = j->cr[c] - 128;
			}
			for (int i = 0; i < STEP; i++) {
				const int l = light[i] >> 1;
				int r = l + ((359 * red[i]) >> 8), g = l - ((88 * blue[i] + 183 * red[i]) >> 8), z = l + ((454 * blue[i]) >> 8);
				r = r < 0 ? 0 : r > 255 ? 255 : r;
				g = g < 0 ? 0 : g > 255 ? 255 : g;
				z = z < 0 ? 0 : z > 255 ? 255 : z;
				to[x + i] = 0xff000000 | r << 16 | g << 8 | z;
			}
		}
	}
}

static void *worker(void *what)
{
	const int me = (int)(long)what;
	setpriority(PRIO_PROCESS, 0, 10);
	for (;;) {
		pthread_mutex_lock(&mutex);
		while (!waiting[me]) pthread_cond_wait(&begin, &mutex);
		pthread_mutex_unlock(&mutex);
		if (jobs[me & 1].on) draw(&jobs[me & 1], me >> 1, WORKERS / 2);
		pthread_mutex_lock(&mutex);
		waiting[me] = 0;
		pthread_cond_signal(&done);
		pthread_mutex_unlock(&mutex);
	}
	return 0;
}

static struct buffer *find(const uint32_t *frame)
{
	for (int exact = 1; exact >= 0; exact--)
		for (char *at = known.cameras.from; at < known.cameras.to; at += sizeof(struct camera)) {
			const struct camera *c = (const struct camera *)at;
			if (c->id == frame[0] && (!exact || c->group == frame[2]) && frame[1] < (c->buffers.to - c->buffers.from) / 0x68)
				return (struct buffer *)(c->buffers.from + frame[1] * 0x68);
		}
	return 0;
}

static const char *unwrap(const struct list *outer)
{
	if (outer->count != 1 || !outer->first) return 0;
	const struct list *inner = (const struct list *)outer->first;
	return inner->count == 1 ? inner->first : 0;
}

static const uint8_t *steady(int eye, const uint8_t *from, size_t size, size_t at)
{
	if (!copying) return from;
	if (copy_size[eye] < at + size) {
		if (at) return from;
		copy[eye] = realloc(copy[eye], size * 2);
		copy_size[eye] = size * 2;
	}
	return memcpy(copy[eye] + at, from, size);
}

static int prepare(int eye, struct buffer *b, uint32_t *to)
{
	struct planes p = { 0 };
	struct job *j = &jobs[eye];
	uint32_t shape[10] = { 0 };
	describe(b->hardware, shape);
	memset(j, 0, sizeof(*j));
	j->eye = eye;
	j->w = shape[0];
	j->h = shape[1];
	j->to = to;
	int r = lock_planes(b->hardware, 3, -1, 0, &p);
	if (!r && p.count >= 3) {
		j->row = p.plane[0].row;
		j->crow = p.plane[1].row;
		j->cpixel = p.plane[1].pixel;
		const uint8_t *cb = p.plane[1].data, *cr = p.plane[2].data, *first = cb < cr ? cb : cr;
		size_t size = (size_t)j->row * j->h;
		j->y = steady(eye, p.plane[0].data, size, 0);
		const uint8_t *c = steady(eye, first, (size_t)j->crow * (j->h / 2), size);
		j->cb = c + (cb - first);
		j->cr = c + (cr - first);
	} else {
		void *data = 0;
		if (!r) unlock(b->hardware, 0);
		r = lock_one(b->hardware, 3, -1, 0, &data);
		if (r || !data) {
			if (failed++ < 5) printf("q3eyes: a picture cannot be read: %d, format %#x, %u x %u\n", r, shape[3], shape[0], shape[1]);
			return 0;
		}
		j->row = shape[6];
		j->y = steady(eye, data, (size_t)j->row * j->h, 0);
	}
	if (words == 1) printf("q3eyes: eye %d: %u x %u, format %#x, usage %#lx, %u planes, row %u, colour row %u every %u\n", eye, shape[0], shape[1], shape[3], (unsigned long)b->usage, p.count, j->row, j->crow, j->cpixel);
	j->on = 1;
	return 1;
}

static double moment(uint64_t stamp, double now)
{
	double t = stamp * 1e-9, boot = seconds(CLOCK_BOOTTIME) - now;
	if (t < now + 0.002 && t > now - 0.25) return t;
	if (t - boot < now + 0.002 && t - boot > now - 0.25) return t - boot;
	return now - 0.035;
}

static void picture(void *f, void *sets_)
{
	const char *s = unwrap(sets_);
	if (!s) {
		if (!total++) printf("q3eyes: the picture sets look different from what was expected\n");
		return;
	}
	const int count = *(const uint8_t *)(s + 0x419);
	if (!words) printf("q3eyes: %d frames in a set\n", count);
	const double now = seconds(CLOCK_MONOTONIC);
	struct buffer *held[2] = { 0, 0 };
	const uint32_t *frames[2] = { 0, 0 };
	sets++;
	total++;
	if (now - last < between) return;
	last = now;
	for (int i = 0; i < count && i < 10; i++) {
		const uint32_t *frame = (const uint32_t *)(s + 8 + i * 0x68);
		if (words < 6) {
			printf("q3eyes: frame:");
			for (int k = 0; k < 26; k++) printf(" %x", frame[k]);
			printf("\n");
		}
		for (int eye = 0; eye < 2; eye++) if (frame[0] == map->id[eye]) frames[eye] = frame;
	}
	words++;
	const uint32_t slot = (head->newest + 1) % SLOTS;
	uint32_t *to = (uint32_t *)(shared + HEAD + (size_t)slot * map->w * 2 * map->h * 4);
	for (int eye = 0; eye < 2; eye++) {
		jobs[eye].on = 0;
		if (!frames[eye] || frames[eye][3] < 2) continue;
		held[eye] = find(frames[eye]);
		if (!held[eye] && failed++ < 5) printf("q3eyes: camera %u has no buffer %u\n", frames[eye][0], frames[eye][1]);
		if (held[eye] && !prepare(eye, held[eye], to)) held[eye] = 0;
	}
	if (held[0] || held[1]) {
		const double taken = moment(*(const uint64_t *)(frames[held[0] ? 0 : 1] + 16), now);
		pthread_mutex_lock(&mutex);
		for (int i = 0; i < WORKERS; i++) waiting[i] = 1;
		pthread_cond_broadcast(&begin);
		for (int i = 0; i < WORKERS; i++) while (waiting[i]) pthread_cond_wait(&done, &mutex);
		pthread_mutex_unlock(&mutex);
		head->time[slot] = taken;
		__atomic_thread_fence(__ATOMIC_RELEASE);
		head->newest = slot;
		head->count++;
		shown++;
		const double used = seconds(CLOCK_MONOTONIC) - now;
		busy += used;
		delay += now - taken;
		if (used > slowest) slowest = used;
		usual = usual ? usual + (used - usual) / 8 : used;
		between = usual * 2 < FASTEST ? FASTEST : usual * 2 > SLOWEST ? SLOWEST : usual * 2;
		if (!copying && shown == 3 && used > 0.030) {
			copying = 1;
			printf("q3eyes: reading is slow (%.0f ms), pictures are copied first\n", used * 1000);
		}
	}
	for (int eye = 0; eye < 2; eye++) if (held[eye]) unlock(held[eye]->hardware, 0);
}

static void *table[] = { nothing, nothing, nothing, nothing, nothing, nothing, picture }, *function[] = { table };

static void *sym(void *lib, const char *name)
{
	void *f = lib ? dlsym(lib, name) : 0;
	if (!f) { printf("q3eyes: %s\n", dlerror()); exit(1); }
	return f;
}

static int load(const char *path)
{
	FILE *f = fopen(path, "rb");
	if (!f) return 0;
	fseek(f, 0, SEEK_END);
	long size = ftell(f);
	fseek(f, 0, SEEK_SET);
	map = malloc(size);
	size_t got = fread(map, 1, size, f);
	fclose(f);
	return got == (size_t)size && size > (long)sizeof(*map) && map->magic == MAGIC && map->w % STEP == 0 && map->gw == map->w / STEP + 1 && map->gh == map->h / STEP + 1 &&
		(size_t)size == sizeof(*map) + (size_t)map->gw * map->gh * 16;
}

int main(int argc, char **argv)
{
	setvbuf(stdout, 0, _IOLBF, 0);
	if (!load(argc > 1 ? argv[1] : "/q2/eyes.map")) { printf("q3eyes: no lens map\n"); return 1; }
	const size_t size = HEAD + (size_t)SLOTS * map->w * 2 * map->h * 4;
	if (ftruncate(0, size) || (shared = mmap(0, size, PROT_READ | PROT_WRITE, MAP_SHARED, 0, 0)) == MAP_FAILED) { printf("q3eyes: no shared memory\n"); return 1; }
	head = (struct head *)shared;
	head->w = map->w * 2;
	head->h = map->h;
	head->slots = SLOTS;
	head->newest = head->count = 0;
	head->magic = MAGIC;
	signal(SIGTERM, ended);
	void *window = dlopen("libnativewindow.so", RTLD_NOW), *hidl = dlopen("libhidlbase.so", RTLD_NOW), *lib = dlopen("libvrsensors-hidlwrapper.so", RTLD_NOW);
	lock_planes = sym(window, "AHardwareBuffer_lockPlanes");
	lock_one = sym(window, "AHardwareBuffer_lock");
	unlock = sym(window, "AHardwareBuffer_unlock");
	describe = sym(window, "AHardwareBuffer_describe");
	struct ptr (*self)(void) = sym(hidl, "_ZN7android8hardware12ProcessState4selfEv");
	void (*threads)(void *) = sym(hidl, "_ZN7android8hardware12ProcessState15startThreadPoolEv");
	struct ptr (*provider)(void) = sym(lib, "_ZN3OVR7Sensors11HidlWrapper2v120createCameraProviderEv");
	struct ptr (*compositor)(void) = sym(lib, "_ZN3OVR7Sensors11HidlWrapper2v122createStreamCompositorEv");
	pthread_t t;
	for (long i = 0; i < WORKERS; i++) pthread_create(&t, 0, worker, (void *)i);
	threads(self().p);
	void **cameras = provider().p;
	if (!cameras) { printf("q3eyes: the sensors service does not run\n"); return 1; }
	struct text cams = text("color"), who = text("q3eyes");
	struct maybe what = { text("cam2bridge"), 1 };
	void **stream = ((struct ptr (*)(void *, struct text *, struct text *, struct maybe *))((void **)cameras[0])[14])(cameras, &cams, &who, &what).p;
	if (!stream) { printf("q3eyes: no colour cameras\n"); return 1; }
	known = ((struct metadata (*)(void *))((void **)stream[0])[2])(stream);
	for (char *c = known.cameras.from; c < known.cameras.to; c += sizeof(struct camera))
		printf("q3eyes: camera %u of group %u has %ld buffers\n", ((struct camera *)c)->id, ((struct camera *)c)->group, (long)(((struct camera *)c)->buffers.to - ((struct camera *)c)->buffers.from) / 0x68);
	void **maker = compositor().p, **composite = ((struct ptr (*)(void *, struct text *))((void **)maker[0])[2])(maker, &who).p;
	void **handle = ((void **(*)(void *))((void **)stream[0])[3])(stream);
	struct call each = { "", function };
	((void (*)(void *, struct call *))((void **)handle[0])[5])(handle, &each);
	((void (*)(void *, void *))((void **)handle[0])[2])(handle, composite);
	int (*wait)(void *, struct limit *) = ((void **)composite[0])[2];
	((void (*)(void *))((void **)stream[0])[5])(stream);
	printf("q3eyes: started\n");
	const double from = seconds(CLOCK_MONOTONIC);
	for (double said = from; !stop; ) {
		wait(composite, &(struct limit){ 100000000 });
		const double now = seconds(CLOCK_MONOTONIC);
		if (known.cameras.from == known.cameras.to) known = ((struct metadata (*)(void *))((void **)stream[0])[2])(stream);
		if (!total && now - from > 15) { printf("q3eyes: no picture in 15 s\n"); break; }
		if (now - said >= 5) {
			printf("q3eyes: %d picture pairs, %d shown, %.1f ms work (longest %.1f), %.1f ms old when they arrive, at most %.0f a second\n", sets, shown, shown ? busy / shown * 1000 : 0, slowest * 1000, shown ? delay / shown * 1000 : 0, 1 / between);
			sets = shown = 0;
			busy = delay = slowest = 0;
			said = now;
		}
	}
	((void (*)(void *))((void **)stream[0])[6])(stream);
	head->magic = 0;
	printf("q3eyes: stopped\n");
	fflush(stdout);
	_exit(0);
}
