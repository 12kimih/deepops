/* The clock both programs see: real time stands still at $JUDGE_NOW (or at the seconds in the
   file $JUDGE_NOW names, read at each call, which a case may move). Preloaded into each run,
   so that what a program says of the time is compared too. Waits go by the monotonic clock,
   which is left alone. The time since the boot stands still too where $JUDGE_UPTIME says it,
   and the monotonic clock where $JUDGE_MONOTONIC does, for a case that waits for nothing.

   Where $JUDGE_NOW is a file, a program's sleep passes at once: the file and both of the
   program's clocks move on by it, so a daemon's rounds and a client's waits before its next
   try are judged without waiting. A sleep is a wait for nothing but time, of a second or
   more: a wait for a descriptor stays real, and so do the shorter ones, which are how a
   program looks again whether a child has ended. $JUDGE_END, "SECONDS SIGNAL", sends the
   program that signal in the sleep that would pass that time. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/select.h>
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

/* The seconds this program slept so far. Each sleep counts in whole seconds, a part as one: a
   program that sleeps for what is left of its time has then none left, however little of it
   the program itself used up. */
static long slept;

/* Whether a sleep of so many milliseconds passed at once: 0 for one that is to be waited for,
   -1 where a signal cut it short. */
static int passes(long milliseconds) {
    const char *file = getenv("JUDGE_NOW"), *end = getenv("JUDGE_END");
    char text[32];
    long until = 0;
    int sent = 0;
    if (!file || *file != '/' || milliseconds < 1000) return 0;
    /* A millisecond more is none: ct_sys::signals::sleep asks for one more than its time. */
    long seconds = (milliseconds + 998) / 1000, then = now() + seconds;
    if (end && sscanf(end, "%ld %d", &until, &sent) == 2 && then > until) {
        raise(sent);
        errno = EINTR;
        return -1;
    }
    int fd = open(file, O_WRONLY | O_TRUNC | O_CLOEXEC);
    if (fd < 0) return 0;
    int length = snprintf(text, sizeof text, "%ld", then);
    ssize_t written = write(fd, text, length);
    close(fd);
    slept += seconds;
    return written == length ? 1 : -1;
}

int select(int count, fd_set *in, fd_set *out, fd_set *other, struct timeval *wait) {
    static int (*own)(int, fd_set *, fd_set *, fd_set *, struct timeval *);
    if (count == 0 && wait) {
        int passed = passes(wait->tv_sec * 1000 + (wait->tv_usec + 999) / 1000);
        if (passed) return passed < 0 ? -1 : 0;
    }
    if (!own)
        own = (int (*)(int, fd_set *, fd_set *, fd_set *, struct timeval *))dlsym(RTLD_NEXT, "select");
    return own(count, in, out, other, wait);
}

int poll(struct pollfd *fds, nfds_t count, int wait) {
    static int (*own)(struct pollfd *, nfds_t, int);
    if (count == 0) {
        int passed = passes(wait);
        if (passed) return passed < 0 ? -1 : 0;
    }
    if (!own) own = (int (*)(struct pollfd *, nfds_t, int))dlsym(RTLD_NEXT, "poll");
    return own(fds, count, wait);
}

int clock_nanosleep(clockid_t clock, int flags, const struct timespec *wait, struct timespec *left) {
    static int (*own)(clockid_t, int, const struct timespec *, struct timespec *);
    if (!(flags & TIMER_ABSTIME)) {
        int passed = passes(wait->tv_sec * 1000 + (wait->tv_nsec + 999999) / 1000000);
        if (passed < 0 && left) *left = *wait;
        if (passed) return passed < 0 ? EINTR : 0;
    }
    if (!own)
        own = (int (*)(clockid_t, int, const struct timespec *, struct timespec *))dlsym(RTLD_NEXT,
                                                                                        "clock_nanosleep");
    return own(clock, flags, wait, left);
}

int clock_gettime(clockid_t clock, struct timespec *at) {
    static int (*own)(clockid_t, struct timespec *);
    if (clock == CLOCK_REALTIME || clock == CLOCK_REALTIME_COARSE) {
        at->tv_sec = now();
        at->tv_nsec = 0;
        return 0;
    }
    const char *still = clock == CLOCK_BOOTTIME    ? getenv("JUDGE_UPTIME")
                        : clock == CLOCK_MONOTONIC ? getenv("JUDGE_MONOTONIC")
                                                   : NULL;
    if (still) {
        double seconds = atof(still);
        at->tv_sec = (time_t)seconds;
        at->tv_nsec = (long)((seconds - (double)at->tv_sec) * 1e9);
        return 0;
    }
    if (!own) own = (int (*)(clockid_t, struct timespec *))dlsym(RTLD_NEXT, "clock_gettime");
    int said = own(clock, at);
    if (said == 0 && clock == CLOCK_MONOTONIC) at->tv_sec += slept;
    return said;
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
