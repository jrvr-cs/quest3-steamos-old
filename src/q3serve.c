#define _GNU_SOURCE
#include <errno.h>
#include <net/if.h>
#include <netinet/in.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>

static int fail(const char *what)
{
	perror(what);
	return 1;
}

int main(int argc, char **argv)
{
	struct sockaddr_in6 at = { .sin6_family = AF_INET6 };
	int one = 1, server;

	if (argc < 4) {
		fprintf(stderr, "usage: q3serve <interface> <port> <program> [argument ...]\n");
		return 2;
	}
	at.sin6_port = htons(atoi(argv[2]));
	server = socket(AF_INET6, SOCK_STREAM | SOCK_CLOEXEC, 0);
	if (server < 0) return fail("socket");
	if (setsockopt(server, SOL_SOCKET, SO_BINDTODEVICE, argv[1], strlen(argv[1]) + 1)) return fail(argv[1]);
	setsockopt(server, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
	if (bind(server, (struct sockaddr *)&at, sizeof(at)) || listen(server, 1)) return fail("bind");
	for (;;) {
		int peer = accept4(server, NULL, NULL, SOCK_CLOEXEC);
		pid_t child;

		if (peer < 0) {
			if (errno == EINTR || errno == ECONNABORTED) continue;
			return fail("accept");
		}
		child = fork();
		if (!child) {
			alarm(60);
			dup2(peer, 1);
			execv(argv[3], argv + 3);
			_exit(127);
		}
		if (child > 0) waitpid(child, NULL, 0);
		close(peer);
	}
}
