#include <android/log.h>
#include <dlfcn.h>
#include <poll.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "loud.h"

#define SESSION 100
#define FRAMES 960

struct media { uint32_t rate, channels, format, data_format; };
struct aif { char name[32]; uint32_t dir; };
struct bufcfg { uint32_t count; size_t size, max_metadata; };

static const struct output {
	const char *name, *aif;
	uint32_t key, format;
} outputs[] = {
	{ "speakers", "TDM-LPAIF_WSA-RX-PRIMARY", 0xA2000001, 5 },
	{ "headphones", "MI2S-LPAIF-RX-PRIMARY", 0xA2000002, 2 },
};

static volatile int stop;
static void ended(int number) { stop = 1; }

#define F(name) ({ void *f = dlsym(agm, name); if (!f) { printf("no %s\n", name); return 1; } (int (*)())f; })
#define DO(name, ...) do { int r = F(name)(__VA_ARGS__); printf("%s: %d\n", name, r); if (r) return 1; } while (0)

int main(int argc, char **argv)
{
	static struct aif list[256];
	static int16_t pcm[FRAMES * 2];
	static uint8_t config[1024];
	static struct loud state;
	const struct output *to = &outputs[argc > 1 && !strcmp(argv[1], "headphones")];
	struct media stream = { 48000, 2, 2, 1 }, device = { 48000, 2, to->format, 1 };
	uint32_t what[] = { 2, 0xA1000000, 0xA100000E, 0xAB000000, 1, 0, 0, 0 };
	uint32_t dev[] = { 1, 0xA2000000, to->key, 0, 0, 0 };
	uint32_t pp[] = { 2, 0xA2000000, to->key, 0xAC000000, 0xAC000002, 0, 0, 0 };
	struct bufcfg buf = { 4, sizeof(pcm), 0 };
	struct pollfd more = { STDIN_FILENO, POLLIN, 0 };
	struct timespec a, b;
	size_t n = 0;
	uint64_t h = 0;
	int id = -1, bad = 0, sent = 0, quiet = 0;

	setvbuf(stdout, NULL, _IONBF, 0);
	__android_log_set_logger(__android_log_stderr_logger);
	signal(SIGTERM, ended);
	while (!stop && poll(&more, 1, 500) <= 0);
	if (stop) { printf("0 of 0 buffers refused\n"); return 0; }
	void *agm = dlopen("libagm.so", RTLD_NOW);
	if (!agm) { printf("%s\n", dlerror()); return 1; }

	DO("agm_init");
	F("agm_get_aif_info_list")(NULL, &n);
	if (n > 256) n = 256;
	DO("agm_get_aif_info_list", list, &n);
	for (size_t i = 0; i < n; i++) if (!strcmp(list[i].name, to->aif)) id = i;
	printf("%zu connections, %s are %d\n", n, to->name, id);
	if (id < 0) return 1;

	DO("agm_aif_set_media_config", id, &device);
	DO("agm_aif_set_metadata", id, (uint32_t)sizeof(dev), dev);
	DO("agm_session_set_metadata", SESSION, (uint32_t)sizeof(what), what);
	DO("agm_session_aif_set_metadata", SESSION, id, (uint32_t)sizeof(pp), pp);
	DO("agm_session_aif_connect", SESSION, id, true);
	DO("agm_session_open", SESSION, 0, &h);
	((uint32_t *)config)[0] = 1;
	DO("agm_session_set_config", h, config, &stream, &buf);
	DO("agm_session_prepare", h);
	DO("agm_session_start", h);
	clock_gettime(CLOCK_MONOTONIC, &a);
	while (!stop) {
		size_t got = 0, c = sizeof(pcm);
		ssize_t r = 1;
		memset(pcm, 0, sizeof(pcm));
		while (got < sizeof(pcm) && poll(&more, 1, 10) > 0 && (r = read(STDIN_FILENO, (char *)pcm + got, sizeof(pcm) - got)) > 0) got += r;
		quiet = got ? 0 : quiet + 1;
		if (r <= 0 || quiet > 150) break;
		if (to == outputs) loud(&state, pcm, FRAMES);
		else for (int i = 0; i < FRAMES * 2; i++) pcm[i] /= 2;
		if (F("agm_session_write")(h, pcm, &c)) bad++;
		sent++;
	}
	clock_gettime(CLOCK_MONOTONIC, &b);
	printf("%d of %d buffers refused, %.2f s of sound went out in %.2f s\n", bad, sent, sent / 50.0,
	       b.tv_sec - a.tv_sec + (b.tv_nsec - a.tv_nsec) / 1e9);
	F("agm_session_stop")(h);
	F("agm_session_close")(h);
	F("agm_session_aif_connect")(SESSION, id, false);
	F("agm_deinit")();
	return bad != 0;
}
