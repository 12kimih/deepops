/* The clock both programs see: real time stands still at $JUDGE_NOW (or at the seconds in the
   file $JUDGE_NOW names, read at each call, which a case may move). Preloaded into each run,
   so that what a program says of the time is compared too. Waits go by the monotonic clock,
   which is left alone. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <stdlib.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

static long now(void) {
    const char *said = getenv("JUDGE_NOW");
    char text[32] = "";
    if (said && *said == '/') {
        int fd = open(said, O_RDONLY | O_CLOEXEC);
        if (fd >= 0) {
            ssize_t got = read(fd, text, sizeof text - 1);
            text[got > 0 ? got : 0] = 0;
            close(fd);
        }
        said = text;
    }
    return said ? atol(said) : 0;
}

int clock_gettime(clockid_t clock, struct timespec *at) {
    static int (*own)(clockid_t, struct timespec *);
    if (clock == CLOCK_REALTIME || clock == CLOCK_REALTIME_COARSE) {
        at->tv_sec = now();
        at->tv_nsec = 0;
        return 0;
    }
    if (!own) own = (int (*)(clockid_t, struct timespec *))dlsym(RTLD_NEXT, "clock_gettime");
    return own(clock, at);
}

time_t time(time_t *at) {
    time_t t = now();
    if (at) *at = t;
    return t;
}

int gettimeofday(struct timeval *at, void *zone) {
    (void)zone;
    at->tv_sec = now();
    at->tv_usec = 0;
    return 0;
}
