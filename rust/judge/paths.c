/* Files of a fixed place (/etc/shadow, /etc/fstab) that a case brings itself: a path that
   $JUDGE_PATHS names ("/etc/fstab=/the/run's/fstab", one a line) is opened, looked at and
   removed at the place given for it. Preloaded into both programs beside the clock, so
   neither needs a setting that only the judge would use. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define OWN(name) \
    static __typeof__(name) *own; \
    if (!own) own = (__typeof__(name) *)dlsym(RTLD_NEXT, #name)
#define MODE \
    mode_t mode = 0; \
    if (flags & (O_CREAT | __O_TMPFILE)) { \
        va_list more; \
        va_start(more, flags); \
        mode = va_arg(more, mode_t); \
        va_end(more); \
    }

static const char *there(const char *path) {
    static __thread char to[4096];
    const char *line = getenv("JUDGE_PATHS");
    size_t length = path ? strlen(path) : 0;
    while (length && line && *line) {
        const char *end = strchrnul(line, '\n');
        if (!strncmp(line, path, length) && line[length] == '=') {
            size_t size = (size_t)(end - line) - length - 1;
            if (size >= sizeof to) abort();
            memcpy(to, line + length + 1, size);
            to[size] = 0;
            return to;
        }
        line = *end ? end + 1 : end;
    }
    return path;
}

int open(const char *path, int flags, ...) { MODE OWN(open); return own(there(path), flags, mode); }
int open64(const char *path, int flags, ...) { MODE OWN(open64); return own(there(path), flags, mode); }
int openat(int at, const char *path, int flags, ...) { MODE OWN(openat); return own(at, there(path), flags, mode); }
int openat64(int at, const char *path, int flags, ...) { MODE OWN(openat64); return own(at, there(path), flags, mode); }
int stat(const char *path, struct stat *st) { OWN(stat); return own(there(path), st); }
int stat64(const char *path, struct stat64 *st) { OWN(stat64); return own(there(path), st); }
int lstat(const char *path, struct stat *st) { OWN(lstat); return own(there(path), st); }
int lstat64(const char *path, struct stat64 *st) { OWN(lstat64); return own(there(path), st); }
int statx(int at, const char *path, int flags, unsigned mask, struct statx *st) {
    OWN(statx);
    return own(at, there(path), flags, mask, st);
}
int unlink(const char *path) { OWN(unlink); return own(there(path)); }
