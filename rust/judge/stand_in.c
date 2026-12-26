/* What stands before every stand-in and before their `cat`, named as the interpreter of a file of
   one line ("#!RECORDER TARGET"), so it is started as RECORDER TARGET FILE ARGUMENTS. A shell in
   its place took as long to start as most stand-ins take for all they do.

   recorder: writes down how the file was called, its name and arguments each with a zero byte
   and a newline after them, in one write to the end of $JUDGE_CALLS, then becomes the target.
   shown: runs the target, `cat`; where it failed at a file, and not with its words sent to
   /dev/null, says so in $JUDGE_BROKEN: a stand-in that shows a file that is not there fails of
   itself (judge.py, WATCH). */
#include <errno.h>
#include <fcntl.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;

/* Appends NAME (where it is one) and the words to the file a variable names. */
static void written(const char *variable, const char *before, char **words, char between) {
    const char *file = getenv(variable);
    size_t size = strlen(before) + 2;
    for (char **word = words; *word; word++) size += strlen(*word) + 1;
    char *all = malloc(size), *at = all;
    if (!file || !all) return;
    at = stpcpy(at, before);
    for (char **word = words; *word; word++) {
        at = stpcpy(at, *word);
        *at++ = between;
    }
    *at++ = '\n';
    int fd = open(file, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0666);
    if (fd < 0 || write(fd, all, at - all) != at - all) perror(file);
    if (fd >= 0) close(fd);
    free(all);
}

static int is_nowhere(int fd) {
    struct stat own, nowhere;
    return fstat(fd, &own) == 0 && stat("/dev/null", &nowhere) == 0 && own.st_rdev == nowhere.st_rdev &&
           S_ISCHR(own.st_mode);
}

int main(int count, char **words) {
    if (count < 3) return 126;
    char *target = words[1], *name = strrchr(words[2], '/');
    if (strstr(words[0], "recorder")) {
        words[2] = name ? name + 1 : words[2];
        written("JUDGE_CALLS", "", words + 2, 0);
        words[2] = target;
        execv(target, words + 2);
        perror(target);
        return errno == ENOENT ? 127 : 126;
    }
    words[2] = target;
    pid_t child;
    int status = 0, failed = posix_spawn(&child, target, NULL, NULL, words + 2, environ);
    if (failed) return 126;
    while (waitpid(child, &status, 0) < 0 && errno == EINTR) {}
    int said = WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
    if (said == 1 && !is_nowhere(2)) written("JUDGE_BROKEN", "cat, not shown: ", words + 3, ' ');
    return said;
}
