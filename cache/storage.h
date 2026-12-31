// Private to query.c. Storage failures are cache misses, never query errors.
#ifndef BIRO_STORAGE_H
#define BIRO_STORAGE_H

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define BIRO_FILE_MAX (1024 * 1024 + 32)

// Pin each component before proceeding. Only root-owned sticky ancestors
// (e.g. /tmp) may be writable by others.
static int biro_subdir(int parent, const char *name, bool private_dir) {
    int flags = O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC;
    int fd = openat(parent, name, flags);
    if (fd < 0 && errno == ENOENT) {
        if (mkdirat(parent, name, 0700) && errno != EEXIST) return -1;
        fd = openat(parent, name, flags);
    }
    if (fd < 0) return -1;
    struct stat st;
    if (!fstat(fd, &st)) {
        bool owner = st.st_uid == geteuid();
        bool root = st.st_uid == 0;
        bool sticky = root && (st.st_mode & S_ISVTX);
        if (private_dir) {
            if (owner && (st.st_mode & 0777) == 0700) return fd;
        } else if ((owner || root) && (sticky || !(st.st_mode & 0022))) return fd;
    }
    close(fd);
    return -1;
}

static int biro_dir(void) {
    const char *base = getenv("XDG_CACHE_HOME");
    const char *suffix = "";
    if (!base || !*base) {
        base = getenv("HOME");
#ifdef __APPLE__
        suffix = "/Library/Caches";
#else
        suffix = "/.cache";
#endif
    }
    if (!base || *base != '/') return -1;
    char path[PATH_MAX];
    int n = snprintf(path, sizeof path, "%s%s", base, suffix);
    if (n < 0 || (size_t)n >= sizeof path) return -1;
    if (strstr(path, "/../") || (n >= 3 && !strcmp(path + n - 3, "/.."))) return -1;
    int fd = open("/", O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (fd < 0) return -1;
    char *save;
    for (char *part = strtok_r(path, "/", &save); part; part = strtok_r(NULL, "/", &save)) {
        int next = biro_subdir(fd, part, false);
        close(fd);
        if (next < 0) return -1;
        fd = next;
    }
    struct stat st;
    int app = -1;
    if (!fstat(fd, &st) && st.st_uid == geteuid() && !(st.st_mode & 0022))
        app = biro_subdir(fd, "biro", true);
    close(fd);
    if (app < 0) return -1;
    int dir = biro_subdir(app, "queries-v1", true);
    close(app);
    return dir;
}

// Only the synchronous CLI thread compiles queries. Pin the directory for
// one document, including all projections. Recheck it on each read/write.
static _Thread_local int biro_document_dir = -1;

void biro_close_query_dir(void) {
    if (biro_document_dir >= 0) close(biro_document_dir);
    biro_document_dir = -1;
}

static bool biro_private_dir(int fd) {
    struct stat st;
    return fd >= 0 && !fstat(fd, &st) && S_ISDIR(st.st_mode) &&
           st.st_uid == geteuid() && (st.st_mode & 0777) == 0700;
}

static bool biro_key_ok(const char *key) {
    return key && strspn(key, "0123456789abcdefABCDEF") == 64 && !key[64];
}

static bool biro_file_ok(const struct stat *st) {
    // Atomic replacement can unlink the old inode between open and fstat.
    return S_ISREG(st->st_mode) && st->st_uid == geteuid() &&
           st->st_nlink <= 1 && (st->st_mode & 07777) == 0600;
}

static uint8_t *biro_read(int dir, const char *key, size_t *len) {
    *len = 0;
    if (!biro_private_dir(dir) || !biro_key_ok(key)) return NULL;
    int fd = openat(dir, key, O_RDONLY | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) return NULL;
    struct stat st;
    uint8_t *data = NULL;
    if (!fstat(fd, &st) && biro_file_ok(&st) && st.st_size > 0 && st.st_size <= BIRO_FILE_MAX) {
        size_t size = (size_t)st.st_size;
        data = malloc(size);
        size_t pos = 0;
        while (data && pos < size) {
            ssize_t n = read(fd, data + pos, size - pos);
            if (n < 0 && errno == EINTR) continue;
            if (n <= 0) break;
            pos += (size_t)n;
        }
        if (pos == size) *len = size;
        else { free(data); data = NULL; }
    }
    close(fd);
    return data;
}

// Concurrent writers may race to replace a key. Readers only see a complete
// file. No fsync is needed because a lost or corrupt entry is recomputed.
static void biro_write(int dir, const char *key, const uint8_t *data, size_t len) {
    if (!biro_private_dir(dir) || !biro_key_ok(key) || !data || !len || len > BIRO_FILE_MAX) return;
    struct stat st;
    if (fstatat(dir, key, &st, AT_SYMLINK_NOFOLLOW) == 0) {
        if (!biro_file_ok(&st)) return;
    } else if (errno != ENOENT) return;

    char tmp[48];
    int fd = -1;
    for (unsigned i = 0; i < 32; i++) {
        snprintf(tmp, sizeof tmp, ".tmp-%ld-%u", (long)getpid(), i);
        fd = openat(dir, tmp, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
        if (fd >= 0) break;
        if (errno != EEXIST) return;
    }
    if (fd < 0) return;
    size_t pos = 0;
    while (pos < len) {
        ssize_t n = write(fd, data + pos, len - pos);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) break;
        pos += (size_t)n;
    }
    if (close(fd) || pos != len || renameat(dir, tmp, dir, key))
        unlinkat(dir, tmp, 0);
}

#endif
