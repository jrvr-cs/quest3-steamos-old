/* q3nbd: SteamOS's disk over the USB cable. Waits for tools/q3s_serve.py on the PC and makes /dev/nbd0 from its
 * connection. The PC connects to the headset, so nothing has to be opened in the PC's firewall.
 * The port after it gives the PC the kernel log, from the start and as it grows (SteamOS's services log there too).
 *
 * q3nbd <network interface> <port> <minutes>
 * q3nbd bootloader     restarts the headset into its boot menu; busybox can't
 *
 * Exits with 0 once the disk is there; a process stays behind that restarts the headset (into Quest OS, nothing is
 * flashed) when the connection ends, when the PC leaves a request unanswered for 90 s, or after <minutes>. It keeps working after switch_root: it is static and needs no file. */
#include <arpa/inet.h>
#include <endian.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/nbd.h>
#include <net/if.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/reboot.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <unistd.h>

#define BLOCK 4096

static void die(const char *what) { perror(what); exit(1); }
static void restart(int sig) { (void)sig; reboot(RB_AUTOBOOT); _exit(1); }

/* on the cable only, never Wi-Fi */
static int listen_on(const char *interface, int port)
{
	struct sockaddr_in6 a = { .sin6_family = AF_INET6, .sin6_port = htons(port) };
	int one = 1, l = socket(AF_INET6, SOCK_STREAM | SOCK_CLOEXEC, 0);

	if (l < 0) die("socket");
	if (setsockopt(l, SOL_SOCKET, SO_BINDTODEVICE, interface, strlen(interface) + 1)) die(interface);
	setsockopt(l, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
	if (bind(l, (void *)&a, sizeof(a)) || listen(l, 1)) die("bind");
	return l;
}

static void send_log(int l)
{
	char record[8192];	/* the kernel gives one record per read */
	ssize_t n;

	for (;;) {
		int s = accept4(l, NULL, NULL, SOCK_CLOEXEC), k = open("/dev/kmsg", O_RDONLY | O_CLOEXEC);

		if (s < 0 || k < 0) _exit(1);
		while ((n = read(k, record, sizeof(record))) > 0 || (n < 0 && errno == EPIPE))	/* EPIPE: some were overwritten */
			if (n > 0 && send(s, record, n, MSG_NOSIGNAL) != n) break;
		close(s); close(k);
	}
}

int main(int argc, char **argv)
{
	struct { char magic[8]; uint64_t size; } hello;
	int one = 1, ready[2], minutes, l, log, s, n;
	char ok = 0;

	if (argc == 2 && !strcmp(argv[1], "bootloader")) {
		sync();
		syscall(SYS_reboot, 0xfee1dead, 672274793, 0xa1b2c3d4, "bootloader");
		die("reboot");
	}
	if (argc != 4 || (minutes = atoi(argv[3])) < 1) {
		fprintf(stderr, "usage: q3nbd <interface> <port> <minutes>\n");
		return 2;
	}
	log = listen_on(argv[1], atoi(argv[2]) + 1);
	l = listen_on(argv[1], atoi(argv[2]));
	if ((s = accept4(l, NULL, NULL, SOCK_CLOEXEC)) < 0) die("accept");
	close(l);
	if (recv(s, &hello, sizeof(hello), MSG_WAITALL) != sizeof(hello) || memcmp(hello.magic, "Q3SDISK1", 8)) {
		fprintf(stderr, "q3nbd: not our server\n");
		return 1;
	}
	setsockopt(s, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
	if ((n = open("/dev/nbd0", O_RDWR | O_CLOEXEC)) < 0) die("/dev/nbd0");
	if (ioctl(n, NBD_SET_BLKSIZE, (unsigned long)BLOCK) ||
	    ioctl(n, NBD_SET_SIZE_BLOCKS, (unsigned long)(be64toh(hello.size) / BLOCK)) ||
	    ioctl(n, NBD_SET_FLAGS, (unsigned long)(NBD_FLAG_HAS_FLAGS | NBD_FLAG_SEND_FLUSH)) ||
	    ioctl(n, NBD_SET_TIMEOUT, 90UL) ||	/* closes the connection, which ends NBD_DO_IT below; a full SSD in the PC was seen to freeze for 56 s */
	    ioctl(n, NBD_SET_SOCK, (unsigned long)s)) die("nbd");

	if (fork() == 0) {
		setsid();
		argv[0][0] = '@';	/* see below */
		signal(SIGHUP, SIG_IGN);
		send_log(log);
	}
	if (pipe(ready)) die("pipe");
	if (fork() == 0) {
		setsid();
		argv[0][0] = '@';	/* systemd leaves processes named like this alone when it shuts down */
		mlockall(MCL_CURRENT);
		signal(SIGHUP, SIG_IGN);
		signal(SIGALRM, restart);
		alarm(minutes * 60);
		write(ready[1], "1", 1);
		close(ready[0]); close(ready[1]);
		ioctl(n, NBD_DO_IT);	/* returns when the connection ends */
		restart(0);
	}
	close(ready[1]);
	return read(ready[0], &ok, 1) == 1 ? 0 : 1;
}
