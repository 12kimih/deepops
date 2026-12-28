/* The clock both programs see: real time stands still at $JUDGE_NOW (or at the seconds in the
   file $JUDGE_NOW names, read at each call, which a case may move). Preloaded into each run,
   so that what a program says of the time is compared too. Waits go by the monotonic clock,
   which is left alone. The time since the boot stands still too where $JUDGE_UPTIME says it,
   and the monotonic clock where $JUDGE_MONOTONIC does, for a case that waits for nothing but
   sleeps: those alone move it on (below), and not what the run itself takes on a busy host.

   Where $JUDGE_NOW is a file, a program's sleep passes at once: the file and both of the
   program's clocks move on by it, so a daemon's rounds and a client's waits before its next
   try are judged without waiting. A sleep is a wait for nothing but time, of a second or
   more: a wait for a descriptor stays real, and so do the shorter ones, which are how a
   program looks again whether a child has ended. A wait for a semaphore is one for nothing but
   time where the program has a single thread, which could give it (Python's Event.wait, that
   a signal's handler ends). $JUDGE_END, "SECONDS SIGNAL", sends the
   program that signal in the sleep that would pass that time.

   $JUDGE_PACE, a whole number, is for a case that must wait: the monotonic clock runs so many
   times as fast, and every wait of the program and of the stand-ins it starts, for a
   descriptor too, takes so many times less. What comes before what stays as it was, so a
   limit of thirty seconds on a stand-in that sleeps for forty is met in three. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <semaphore.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/select.h>
#include <sys/stat.h>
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

/* How many times as fast as the host's the program's time passes. */
static long pace(void) {
    const char *said = getenv("JUDGE_PACE");
    long times = said ? atol(said) : 1;
    return times > 1 ? times : 1;
}

/* A time made shorter by the pace, never to none. */
static struct timespec paced(const struct timespec *wait) {
    long times = pace(), over = wait->tv_sec % times;
    struct timespec less = {wait->tv_sec / times, (over * 1000000000L + wait->tv_nsec + times - 1) / times};
    return less;
}

/* What is left of a wait that a signal cut short, in the program's own time. */
static void unpaced(const struct timespec *rest, struct timespec *left) {
    long times = pace(), nanoseconds = rest->tv_nsec * times;
    left->tv_sec = rest->tv_sec * times + nanoseconds / 1000000000L;
    left->tv_nsec = nanoseconds % 1000000000L;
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
    if (wait && pace() > 1) {
        struct timespec whole = {wait->tv_sec, wait->tv_usec * 1000}, less = paced(&whole);
        struct timeval short_wait = {less.tv_sec, (less.tv_nsec + 999) / 1000};
        return own(count, in, out, other, &short_wait);
    }
    return own(count, in, out, other, wait);
}

int poll(struct pollfd *fds, nfds_t count, int wait) {
    static int (*own)(struct pollfd *, nfds_t, int);
    if (count == 0) {
        int passed = passes(wait);
        if (passed) return passed < 0 ? -1 : 0;
    }
    if (!own) own = (int (*)(struct pollfd *, nfds_t, int))dlsym(RTLD_NEXT, "poll");
    long times = pace();
    return own(fds, count, wait > 0 ? (int)((wait + times - 1) / times) : wait);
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
    if (pace() == 1 || ((flags & TIMER_ABSTIME) && clock != CLOCK_MONOTONIC))
        return own(clock, flags, wait, left);
    struct timespec whole = *wait, rest;
    if (flags & TIMER_ABSTIME) {
        /* Until a time of the program's own clock, which is ahead of the host's: Python's sleep. */
        clock_gettime(clock, &rest);
        whole.tv_sec -= rest.tv_sec;
        whole.tv_nsec -= rest.tv_nsec;
        if (whole.tv_nsec < 0) whole.tv_sec--, whole.tv_nsec += 1000000000L;
        if (whole.tv_sec < 0) return 0;
        flags &= ~TIMER_ABSTIME;
        left = NULL; /* clock_nanosleep(2): it says what is left of a relative wait alone */
    }
    struct timespec less = paced(&whole);
    int said = own(clock, flags, &less, &rest);
    if (said == EINTR && left) unpaced(&rest, left);
    return said;
}

/* What `sleep` waits by. It never passes at once: a stand-in's sleep is there to be waited for. */
int nanosleep(const struct timespec *wait, struct timespec *left) {
    static int (*own)(const struct timespec *, struct timespec *);
    if (!own) own = (int (*)(const struct timespec *, struct timespec *))dlsym(RTLD_NEXT, "nanosleep");
    if (pace() == 1) return own(wait, left);
    struct timespec less = paced(wait), rest;
    int said = own(&less, &rest);
    if (said < 0 && errno == EINTR && left) unpaced(&rest, left);
    return said;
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
        double seconds = atof(still) + (clock == CLOCK_MONOTONIC ? (double)slept : 0);
        at->tv_sec = (time_t)seconds;
        at->tv_nsec = (long)((seconds - (double)at->tv_sec) * 1e9);
        return 0;
    }
    if (!own) own = (int (*)(clockid_t, struct timespec *))dlsym(RTLD_NEXT, "clock_gettime");
    int said = own(clock, at);
    if (said == 0 && clock == CLOCK_MONOTONIC) {
        long times = pace(), nanoseconds = at->tv_nsec * times;
        at->tv_sec = at->tv_sec * times + nanoseconds / 1000000000L + slept;
        at->tv_nsec = nanoseconds % 1000000000L;
    }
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

/* Whether the program is a single thread: each has a directory here. */
static int alone(void) {
    struct stat tasks;
    return stat("/proc/self/task", &tasks) == 0 && tasks.st_nlink == 3;
}

/* A wait for a semaphore until a time of the program's own clock. */
int sem_clockwait(sem_t *semaphore, clockid_t clock, const struct timespec *until) {
    static int (*own)(sem_t *, clockid_t, const struct timespec *);
    static int (*host)(clockid_t, struct timespec *);
    if (sem_trywait(semaphore) == 0) return 0;
    struct timespec at, left = *until;
    clock_gettime(clock, &at);
    left.tv_sec -= at.tv_sec;
    left.tv_nsec -= at.tv_nsec;
    if (left.tv_nsec < 0) left.tv_sec--, left.tv_nsec += 1000000000L;
    if (left.tv_sec < 0) left.tv_sec = left.tv_nsec = 0;
    if (alone()) {
        int passed = passes(left.tv_sec * 1000 + (left.tv_nsec + 999999) / 1000000);
        if (passed > 0) errno = ETIMEDOUT;
        if (passed) return -1;
    }
    if (!own) own = (int (*)(sem_t *, clockid_t, const struct timespec *))dlsym(RTLD_NEXT, "sem_clockwait");
    if (!host) host = (int (*)(clockid_t, struct timespec *))dlsym(RTLD_NEXT, "clock_gettime");
    left = paced(&left);
    host(CLOCK_MONOTONIC, &at);
    at.tv_sec += left.tv_sec;
    at.tv_nsec += left.tv_nsec;
    if (at.tv_nsec >= 1000000000L) at.tv_sec++, at.tv_nsec -= 1000000000L;
    return own(semaphore, CLOCK_MONOTONIC, &at);
}

int sem_timedwait(sem_t *semaphore, const struct timespec *until) {
    return sem_clockwait(semaphore, CLOCK_REALTIME, until);
}
