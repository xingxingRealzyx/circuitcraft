/* Deterministic faults for the native worker. No network or external programs.
 * In case the supervising test fails, alarm bounds the lifetime of every child.
 */
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static char block[16384];

static void put(int fd, size_t bytes, char value) {
    memset(block, value, sizeof(block));
    while (bytes) {
        ssize_t n = write(fd, block, bytes < sizeof(block) ? bytes : sizeof(block));
        if (n <= 0) _exit(9);
        bytes -= (size_t)n;
    }
}

static size_t consume(void) {
    ssize_t n;
    size_t bytes = 0;
    while ((n = read(0, block, sizeof(block))) > 0) bytes += (size_t)n;
    if (n < 0) _exit(8);
    return bytes;
}

int main(int argc, char **argv) {
    const char *base = strrchr(argv[0], '/');
    const char *mode = base ? base + 1 : argv[0];
    const char *marker = getenv("CRAFT_STRESS_READY");
    if (!marker) return 6;
    alarm(10);
    if (getpgrp() != getpid()) return 7;
    signal(SIGTERM, SIG_IGN);
    FILE *ready = fopen(marker, "w");
    if (!ready) return 6;
    fprintf(ready, "%d\n", getpid());
    fclose(ready);
    if (!strncmp(mode, "caps", 4)) {
        if (argc != 2 || strcmp(argv[1], "--capabilities") || consume()) return 5;
        if (!strcmp(mode, "caps-wait")) pause();
        if (!strcmp(mode, "caps-version")) {
            puts("{\"format\":\"circuitcraft.capabilities/1\",\"product\":\"circuitcraft\","
                 "\"version\":\"not-the-app\",\"commands\":{\"solve\":\"circuitcraft.result/1\"},"
                 "\"matrix\":[\"sparse\"],\"limits\":{\"netlist_bytes\":2097152}}");
            return 0;
        }
        put(1, !strcmp(mode, "caps-full") ? 65536 : 65535, 'c');
        return 0;
    }
    if (argc != 5 || strcmp(argv[1], "solve") || strcmp(argv[2], "--matrix")
        || strcmp(argv[3], "sparse") || strcmp(argv[4], "-")) return 4;
    if (!strcmp(mode, "blocked")) pause();
    if (!strcmp(mode, "closed")) {
        close(0); close(1); close(2);
        pause();
    }
    if (!strcmp(mode, "broken")) {
        close(0);
        put(1, 128, 'x');
        put(2, 4 * 1024 * 1024, 'd');
        return 1;
    }
    if (!strcmp(mode, "flood")) {
        for (;;) put(2, 65536, 'e');
    }
    if (!strcmp(mode, "duplex")) {
        for (int i = 0; i < 64; ++i) {
            put(1, 32768, 'a');
            put(2, 32768, 'b');
        }
        return consume() == 2 * 1024 * 1024 ? 0 : 3;
    }
    consume();
    if (!strcmp(mode, "orphan")) {
        pid_t pid = fork();
        if (pid < 0) return 2;
        if (pid == 0) { alarm(10); pause(); _exit(9); }
        put(1, 12, 'z');
    } else if (!strcmp(mode, "memory")) {
        volatile char *memory = malloc(24 * 1024 * 1024);
        if (!memory) return 2;
        for (int k = 0; k < 24 * 1024 * 1024; k += 4096) memory[k] = 1;
        pause();
    } else if (!strcmp(mode, "oversize")) {
        put(1, 96 * 1024 * 1024 + 1, 'x');
    } else if (!strcmp(mode, "invalid")) {
        put(1, 1, (char)0xff);
    } else if (!strcmp(mode, "signal")) {
        kill(getpid(), SIGKILL);
    }
    return 0;
}
