/* A host of the case's own, for programs that act on files: preloaded beside clock.c where a
   case has HOST, whose settings $JUDGE_HOST names, one a line, its words apart by a tab:

     path FROM TO            what is looked at, read as a link, opened, started or removed at FROM, or
                             below it, is at TO
                             (/proc/self/mounts, /etc/login.defs, a command by its whole path)
     owner INODE UID         who owns an inode
     device INODE            the inode is on another filesystem; with MAJ:MIN after it, on
                             that device
     changed INODE SECONDS   when the inode last changed, which nobody can set
     used INODE SECONDS      when the inode was last read, which anyone who lists a directory
                             moves
     space SIZE BLOCKS FREE AVAILABLE    what statvfs says; `space ERRNO`: it fails so
     passwd FILE, group FILE the accounts and groups, and no others
     euid UID                who the program runs as
     quota UID BYTES FILES MOST_BYTES MOST_FILES    what an account holds of every filesystem and
                             its hard limits, however it is asked; `quota UID errno N`: it fails so
     sockets ERRNO           no socket of this host's own kind (AF_UNIX) is given, as in a service
                             whose unit allows none: the making of one fails so
     chown real              a new owner is given and not written down, for a run that is root of
                             a host of its own (world.py)
     at ACT NAME NTH errno N        the NTH time ACT is done to an entry whose name matches NAME
                                    (fnmatch) it fails
     at ACT NAME NTH run COMMAND    COMMAND is run just before it: a person who is as fast

   ACT is what is done, by whatever function of the C library: stat (by a path), list (a
   directory opened), open (anything else), mkdir, link, unlink (rmdir too), rename (NAME:
   where to), write, fsync or chown. A rule of `at` holds for the program judged, not for those
   it starts. No owner is ever changed on the disk: a chown is written down, in the calls of the
   run ($JUDGE_CALLS) and for the rest of the run, so nobody has to be root.

   It sees only what goes through the C library. The number of each line that was used is
   written to $JUDGE_HOST.used, and the judge fails a run that never came by one. */
#define _GNU_SOURCE
#include <dirent.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <fnmatch.h>
#include <grp.h>
#include <limits.h>
#include <pwd.h>
#include <spawn.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/quota.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/syscall.h>
#include <sys/sysmacros.h>
#include <unistd.h>

#define RULES 4096
#define QUOTACTL_FD 443 /* newer than the headers of the oldest system */
#define WORDS 7
static struct rule {
    char *word[WORDS];
    int seen, used;
} rules[RULES];
static int count, judged, busy;

#define OWN(name) \
    static __typeof__(&name) own; \
    if (!own) own = (__typeof__(&name))dlsym(RTLD_NEXT, #name)

static struct rule *added(void) {
    if (count == RULES) {
        fprintf(stderr, "judge/host.c: more than %d settings\n", RULES);
        abort();
    }
    return &rules[count++];
}

__attribute__((constructor)) static void start(void) {
    const char *file = getenv("JUDGE_HOST"), *first = getenv("JUDGE_PID");
    char pid[16], line[2 * PATH_MAX];
    snprintf(pid, sizeof pid, "%d", (int)getpid());
    if (!first) setenv("JUDGE_PID", pid, 1);
    judged = !first || !strcmp(first, pid);
    FILE *f = file ? fopen(file, "re") : NULL;
    while (f && fgets(line, sizeof line, f)) {
        line[strcspn(line, "\n")] = 0;
        char *rest = strdup(line), *word;
        struct rule *r = added();
        for (int i = 0; i < WORDS && (word = strsep(&rest, "\t")); i++) r->word[i] = word;
    }
    if (f) fclose(f);
}

static void use(struct rule *r) {
    char name[PATH_MAX], number[16];
    if (r->used++) return;
    int kept = errno;
    snprintf(name, sizeof name, "%s.used", getenv("JUDGE_HOST") ? getenv("JUDGE_HOST") : "/dev/null");
    int fd = (int)syscall(SYS_openat, AT_FDCWD, name, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0600);
    int length = snprintf(number, sizeof number, "%d\n", (int)(r - rules));
    if (fd < 0 || syscall(SYS_write, fd, number, length) != length) abort();
    syscall(SYS_close, fd);
    errno = kept;
}

/* The last setting of a kind, with this second word where one is given. */
static struct rule *rule(const char *kind, const char *second) {
    for (int i = count - 1; i >= 0; i--)
        if (rules[i].word[0] && !strcmp(rules[i].word[0], kind)
            && (!second || (rules[i].word[1] && !strcmp(rules[i].word[1], second)))) {
            use(&rules[i]);
            return &rules[i];
        }
    return NULL;
}

/* Where a path is really read: INTO holds the answer where it stands elsewhere. */
static const char *read_at(const char *path, char *into) {
    for (int i = count - 1; path && i >= 0; i--) {
        struct rule *r = &rules[i];
        if (!r->word[0] || strcmp(r->word[0], "path")) continue;
        size_t length = strlen(r->word[1]);
        if (strncmp(path, r->word[1], length) || (path[length] && path[length] != '/')) continue;
        use(r);
        snprintf(into, PATH_MAX, "%s%s", r->word[2], path + length);
        return into;
    }
    return path;
}

/* What the settings say happens at an act: 0, or -1 with errno set. */
static int event(const char *act, const char *path) {
    if (!judged || busy || !path) return 0;
    const char *slash = strrchr(path, '/');
    const char *name = slash && slash[1] ? slash + 1 : path;
    for (int i = 0; i < count; i++) {
        struct rule *r = &rules[i];
        if (!r->word[0] || strcmp(r->word[0], "at") || !r->word[5]) continue;
        if (strcmp(r->word[1], act) || fnmatch(r->word[2], name, 0)) continue;
        if (++r->seen != atoi(r->word[3])) continue;
        use(r);
        if (!strcmp(r->word[4], "errno")) {
            errno = atoi(r->word[5]);
            return -1;
        }
        char *preload = strdup(getenv("LD_PRELOAD") ? getenv("LD_PRELOAD") : "");
        busy = 1;
        unsetenv("LD_PRELOAD");
        if (system(r->word[5])) abort();
        setenv("LD_PRELOAD", preload, 1);
        busy = 0;
        free(preload);
    }
    return 0;
}

static const char *of_fd(int fd, char *into) {
    char link[32];
    snprintf(link, sizeof link, "/proc/self/fd/%d", fd);
    ssize_t n = syscall(SYS_readlinkat, AT_FDCWD, link, into, PATH_MAX - 1);
    into[n > 0 ? n : 0] = 0;
    return into;
}

static struct rule *of_inode(const char *kind, unsigned long long number) {
    char inode[24];
    snprintf(inode, sizeof inode, "%llu", number);
    return rule(kind, inode);
}

static int changed(struct stat *st, int done) {
    if (done || !count) return done;
    struct rule *r = of_inode("owner", st->st_ino);
    if (r) st->st_uid = (uid_t)strtoul(r->word[2], NULL, 10);
    struct rule *disk = of_inode("device", st->st_ino), *change = of_inode("changed", st->st_ino),
                *use = of_inode("used", st->st_ino);
    unsigned major, minor;
    if (disk && disk->word[2] && sscanf(disk->word[2], "%u:%u", &major, &minor) == 2)
        st->st_dev = makedev(major, minor);
    else if (disk)
        st->st_dev++;
    if (change) st->st_ctim = (struct timespec){.tv_sec = atol(change->word[2])};
    if (use) st->st_atim = (struct timespec){.tv_sec = atol(use->word[2])};
    return done;
}

int stat(const char *path, struct stat *st) {
    OWN(stat);
    char into[PATH_MAX];
    return event("stat", path) ? -1 : changed(st, own(read_at(path, into), st));
}
int lstat(const char *path, struct stat *st) {
    OWN(lstat);
    char into[PATH_MAX];
    return event("stat", path) ? -1 : changed(st, own(read_at(path, into), st));
}
int fstat(int fd, struct stat *st) {
    OWN(fstat);
    return changed(st, own(fd, st));
}
int fstatat(int fd, const char *path, struct stat *st, int flags) {
    OWN(fstatat);
    char into[PATH_MAX];
    return *path && event("stat", path) ? -1 : changed(st, own(fd, read_at(path, into), st, flags));
}
/* The same structures on a 64 bit system. */
int stat64(const char *path, struct stat64 *st) { return stat(path, (struct stat *)st); }
int lstat64(const char *path, struct stat64 *st) { return lstat(path, (struct stat *)st); }
int fstat64(int fd, struct stat64 *st) { return fstat(fd, (struct stat *)st); }
int fstatat64(int fd, const char *path, struct stat64 *st, int flags) {
    return fstatat(fd, path, (struct stat *)st, flags);
}
int statx(int fd, const char *restrict path, int flags, unsigned mask, struct statx *restrict x) {
    OWN(statx);
    if (*path && event("stat", path)) return -1;
    char into[PATH_MAX];
    int done = own(fd, read_at(path, into), flags, mask, x);
    if (done || !count) return done;
    struct rule *r = of_inode("owner", x->stx_ino);
    if (r) x->stx_uid = (unsigned)strtoul(r->word[2], NULL, 10);
    struct rule *disk = of_inode("device", x->stx_ino), *change = of_inode("changed", x->stx_ino),
                *use = of_inode("used", x->stx_ino);
    if (disk && !(disk->word[2] && sscanf(disk->word[2], "%u:%u", &x->stx_dev_major, &x->stx_dev_minor) == 2))
        x->stx_dev_minor++;
    if (change) x->stx_ctime = (struct statx_timestamp){.tv_sec = atol(change->word[2])};
    if (use) x->stx_atime = (struct statx_timestamp){.tv_sec = atol(use->word[2])};
    return done;
}

ssize_t readlink(const char *restrict path, char *restrict text, size_t size) {
    OWN(readlink);
    char into[PATH_MAX];
    return own(read_at(path, into), text, size);
}

static int opened(int fd, const char *path, int flags, mode_t mode) {
    if (event(flags & O_DIRECTORY ? "list" : "open", path)) return -1;
    char into[PATH_MAX];
    return (int)syscall(SYS_openat, fd, read_at(path, into), flags, mode);
}
#define MODE(last) \
    mode_t mode = 0; \
    if (flags & (O_CREAT | __O_TMPFILE)) { \
        va_list more; \
        va_start(more, last); \
        mode = va_arg(more, mode_t); \
        va_end(more); \
    }
int open(const char *path, int flags, ...) { MODE(flags) return opened(AT_FDCWD, path, flags, mode); }
int open64(const char *path, int flags, ...) { MODE(flags) return opened(AT_FDCWD, path, flags, mode); }
int openat(int fd, const char *path, int flags, ...) { MODE(flags) return opened(fd, path, flags, mode); }
int openat64(int fd, const char *path, int flags, ...) { MODE(flags) return opened(fd, path, flags, mode); }
DIR *opendir(const char *path) {
    OWN(opendir);
    char into[PATH_MAX];
    return event("list", path) ? NULL : own(read_at(path, into));
}

int execve(const char *path, char *const argv[], char *const env[]) {
    OWN(execve);
    char into[PATH_MAX];
    return own(read_at(path, into), argv, env);
}
int execv(const char *path, char *const argv[]) { return execve(path, argv, environ); }
int posix_spawnp(pid_t *restrict pid, const char *restrict path, const posix_spawn_file_actions_t *restrict actions,
                 const posix_spawnattr_t *restrict how, char *const argv[restrict], char *const env[restrict]) {
    OWN(posix_spawnp);
    char into[PATH_MAX];
    return own(pid, read_at(path, into), actions, how, argv, env);
}

int mkdir(const char *path, mode_t mode) {
    OWN(mkdir);
    return event("mkdir", path) ? -1 : own(path, mode);
}
int mkdirat(int fd, const char *path, mode_t mode) {
    OWN(mkdirat);
    return event("mkdir", path) ? -1 : own(fd, path, mode);
}
int link(const char *from, const char *to) {
    OWN(link);
    return event("link", to) ? -1 : own(from, to);
}
int linkat(int a, const char *from, int b, const char *to, int flags) {
    OWN(linkat);
    return event("link", to) ? -1 : own(a, from, b, to, flags);
}
int symlink(const char *text, const char *to) {
    OWN(symlink);
    return event("link", to) ? -1 : own(text, to);
}
int symlinkat(const char *text, int fd, const char *to) {
    OWN(symlinkat);
    return event("link", to) ? -1 : own(text, fd, to);
}
int unlink(const char *path) {
    OWN(unlink);
    char into[PATH_MAX];
    return event("unlink", path) ? -1 : own(read_at(path, into));
}
int rmdir(const char *path) {
    OWN(rmdir);
    return event("unlink", path) ? -1 : own(path);
}
int unlinkat(int fd, const char *path, int flags) {
    OWN(unlinkat);
    char into[PATH_MAX];
    return event("unlink", path) ? -1 : own(fd, read_at(path, into), flags);
}
int rename(const char *from, const char *to) {
    OWN(rename);
    return event("rename", to) ? -1 : own(from, to);
}
int renameat(int a, const char *from, int b, const char *to) {
    OWN(renameat);
    return event("rename", to) ? -1 : own(a, from, b, to);
}
int renameat2(int a, const char *from, int b, const char *to, unsigned flags) {
    OWN(renameat2);
    return event("rename", to) ? -1 : own(a, from, b, to, flags);
}
int socket(int domain, int type, int protocol) {
    OWN(socket);
    struct rule *r = domain == AF_UNIX && !busy ? rule("sockets", NULL) : NULL;
    if (!r) return own(domain, type, protocol);
    errno = atoi(r->word[1]);
    return -1;
}
int fsync(int fd) {
    OWN(fsync);
    char path[PATH_MAX];
    return event("fsync", of_fd(fd, path)) ? -1 : own(fd);
}
ssize_t write(int fd, const void *data, size_t size) {
    OWN(write);
    char path[PATH_MAX];
    return count && !busy && event("write", of_fd(fd, path)) ? -1 : own(fd, data, size);
}

/* Writes a new owner or group down, one that stays as -1. */
static int chowned(int fd, const char *path, uid_t uid, gid_t gid, int flags) {
    char whole[2 * PATH_MAX] = "", directory[PATH_MAX];
    int itself = !path || !*path;
    if (itself) of_fd(fd, whole);
    else if (*path == '/' || fd == AT_FDCWD) snprintf(whole, sizeof whole, "%s", path);
    else snprintf(whole, sizeof whole, "%s/%s", of_fd(fd, directory), path);
    if (event("chown", whole)) return -1;
    if (rule("chown", "real"))
        return (int)syscall(SYS_fchownat, fd, itself ? "" : path, uid, gid, itself ? AT_EMPTY_PATH : flags);
    struct stat st;
    busy++; /* looking at it is no act of the program's */
    int gone = itself ? fstat(fd, &st) : fstatat(fd, path, &st, flags & AT_SYMLINK_NOFOLLOW);
    busy--;
    if (gone) return -1;
    FILE *calls = getenv("JUDGE_CALLS") ? fopen(getenv("JUDGE_CALLS"), "ae") : NULL;
    if (calls) {
        fprintf(calls, "chown%c%s%c%d%c%d%c\n", 0, whole, 0, (int)uid, 0, (int)gid, 0);
        fclose(calls);
    }
    if (uid == (uid_t)-1) return 0;
    char inode[24], owner[16];
    snprintf(inode, sizeof inode, "%llu", (unsigned long long)st.st_ino);
    snprintf(owner, sizeof owner, "%u", uid);
    struct rule *r = added();
    r->word[0] = "owner";
    r->word[1] = strdup(inode);
    r->word[2] = strdup(owner);
    /* For the programs this one starts. */
    FILE *file = getenv("JUDGE_HOST") ? fopen(getenv("JUDGE_HOST"), "ae") : NULL;
    if (file) {
        fprintf(file, "owner\t%s\t%s\n", inode, owner);
        fclose(file);
    }
    return 0;
}
int fchown(int fd, uid_t uid, gid_t gid) { return chowned(fd, NULL, uid, gid, 0); }
int chown(const char *path, uid_t uid, gid_t gid) { return chowned(AT_FDCWD, path, uid, gid, 0); }
int lchown(const char *path, uid_t uid, gid_t gid) {
    return chowned(AT_FDCWD, path, uid, gid, AT_SYMLINK_NOFOLLOW);
}
int fchownat(int fd, const char *path, uid_t uid, gid_t gid, int flags) {
    return chowned(fd, path, uid, gid, flags);
}

uid_t geteuid(void) {
    struct rule *r = rule("euid", NULL);
    return r ? (uid_t)strtoul(r->word[1], NULL, 10) : (uid_t)syscall(SYS_geteuid);
}

/* What an account holds, for either way to ask it; 1 where no setting says. */
static int quota_of(int command, int uid, void *into) {
    char number[16];
    snprintf(number, sizeof number, "%d", uid);
    struct rule *r = command == QCMD(Q_GETQUOTA, USRQUOTA) ? rule("quota", number) : NULL;
    if (!r) return 1;
    if (!strcmp(r->word[2], "errno")) {
        errno = atoi(r->word[3]);
        return -1;
    }
    struct dqblk own = {.dqb_curspace = strtoull(r->word[2], NULL, 10),
                        .dqb_curinodes = strtoull(r->word[3], NULL, 10),
                        .dqb_bhardlimit = strtoull(r->word[4], NULL, 10) / 1024,
                        .dqb_ihardlimit = strtoull(r->word[5], NULL, 10),
                        .dqb_valid = QIF_ALL};
    memcpy(into, &own, sizeof own);
    return 0;
}
int quotactl(int command, const char *special, int id, caddr_t into) {
    OWN(quotactl);
    int said = quota_of(command, id, into);
    return said > 0 ? own(command, special, id, into) : said;
}
/* quotactl_fd has no function of its own in the C library: who asks it comes by here. */
long syscall(long number, ...) {
    OWN(syscall);
    long word[6];
    va_list rest;
    va_start(rest, number);
    for (int i = 0; i < 6; i++) word[i] = va_arg(rest, long);
    va_end(rest);
    if (number == QUOTACTL_FD) {
        int said = quota_of((int)word[1], (int)word[2], (void *)word[3]);
        if (said <= 0) return said;
    }
    return own(number, word[0], word[1], word[2], word[3], word[4], word[5]);
}

int statvfs(const char *path, struct statvfs *st) {
    OWN(statvfs);
    struct rule *r = rule("space", NULL);
    if (r && !r->word[2]) {
        errno = atoi(r->word[1]);
        return -1;
    }
    int done = own(path, st);
    if (r && !done) {
        st->f_bsize = st->f_frsize = strtoul(r->word[1], NULL, 10);
        st->f_blocks = strtoul(r->word[2], NULL, 10);
        st->f_bfree = strtoul(r->word[3], NULL, 10);
        st->f_bavail = strtoul(r->word[4], NULL, 10);
    }
    return done;
}
int statvfs64(const char *path, struct statvfs64 *st) { return statvfs(path, (struct statvfs *)st); }

/* The entry of a file of accounts with this name, or this number where no name is given; the
   answer of getpwnam_r, whose *FOUND is NULL for none. */
#define LOOK(kind, get, name_of, number_of) \
    int done = 0; \
    struct rule *r = rule(kind, NULL); \
    FILE *f = r ? fopen(r->word[1], "re") : NULL; \
    *found = NULL; \
    while (f && !(done = get(f, into, text, size, found))) \
        if (name ? !strcmp(into->name_of, name) : into->number_of == number) break; \
    if (f) fclose(f); \
    if (done) *found = NULL; \
    return done == ENOENT ? 0 : done

static int account(const char *name, uid_t number, struct passwd *into, char *text, size_t size,
                   struct passwd **found) {
    LOOK("passwd", fgetpwent_r, pw_name, pw_uid);
}
static int team(const char *name, gid_t number, struct group *into, char *text, size_t size,
                struct group **found) {
    LOOK("group", fgetgrent_r, gr_name, gr_gid);
}
int getpwnam_r(const char *name, struct passwd *into, char *text, size_t size, struct passwd **found) {
    OWN(getpwnam_r);
    return rule("passwd", NULL) ? account(name, 0, into, text, size, found) : own(name, into, text, size, found);
}
int getpwuid_r(uid_t uid, struct passwd *into, char *text, size_t size, struct passwd **found) {
    OWN(getpwuid_r);
    return rule("passwd", NULL) ? account(NULL, uid, into, text, size, found) : own(uid, into, text, size, found);
}
int getgrnam_r(const char *name, struct group *into, char *text, size_t size, struct group **found) {
    OWN(getgrnam_r);
    return rule("group", NULL) ? team(name, 0, into, text, size, found) : own(name, into, text, size, found);
}
int getgrgid_r(gid_t gid, struct group *into, char *text, size_t size, struct group **found) {
    OWN(getgrgid_r);
    return rule("group", NULL) ? team(NULL, gid, into, text, size, found) : own(gid, into, text, size, found);
}
