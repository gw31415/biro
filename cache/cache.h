// Included in the pinned query.c after parsing, before ts_query_new.
// Cache only the validation pass. All query parsing, pointer ownership,
// predicates and language resolution stay with Tree-sitter and kakehashi.
#include "analysis.h"
#include "storage.h"
#include <dlfcn.h>
#ifdef __APPLE__
#include <libproc.h>
#include <CommonCrypto/CommonDigest.h>
typedef CC_SHA256_CTX BiroHash;
#define biro_begin CC_SHA256_Init
#define biro_add CC_SHA256_Update
#define biro_end CC_SHA256_Final
#else
#include <sys/sysmacros.h>
#include <openssl/sha.h>
typedef SHA256_CTX BiroHash;
#define biro_begin SHA256_Init
#define biro_add SHA256_Update
#define biro_end SHA256_Final
#endif

// dladdr names a path, not necessarily the inode that was loaded. Never
// publish old analysis under the digest of a concurrently upgraded parser.
static bool biro_mapped(const TSLanguage *lang, const struct stat *st) {
#ifdef __APPLE__
    struct proc_regionwithpathinfo info;
    if (proc_pidinfo(getpid(), PROC_PIDREGIONPATHINFO, (uintptr_t)lang,
                     &info, sizeof info) != sizeof info) return false;
    const struct vinfo_stat *v = &info.prp_vip.vip_vi.vi_stat;
    return v->vst_dev == st->st_dev && v->vst_ino == st->st_ino;
#else
    FILE *maps = fopen("/proc/self/maps", "re");
    if (!maps) return false;
    bool match = false;
    char *line = NULL;
    size_t cap = 0;
    while (getline(&line, &cap, maps) >= 0) {
        unsigned long lo, hi;
        unsigned major_id, minor_id;
        unsigned long long inode;
        if (sscanf(line, "%lx-%lx %*s %*s %x:%x %llu",
                   &lo, &hi, &major_id, &minor_id, &inode) == 5 &&
            lo <= (uintptr_t)lang && (uintptr_t)lang < hi) {
            match = st->st_dev == makedev(major_id, minor_id) && st->st_ino == inode;
            break;
        }
    }
    free(line);
    fclose(maps);
    return match;
#endif
}

// kakehashi 1.1.0's immortal_library keeps each native grammar mapped
// until exit. Memoize just the last identity per thread, never a query.
static bool biro_parser(const TSLanguage *lang, uint8_t digest[32]) {
    static _Thread_local const TSLanguage *last;
    static _Thread_local uint8_t cached[32];
    if (lang == last) {
        memcpy(digest, cached, 32);
        return true;
    }
    Dl_info info;
    if (!dladdr(lang, &info) || !info.dli_fname || info.dli_fname[0] != '/') return false;
    int fd = open(info.dli_fname, O_RDONLY | O_CLOEXEC | O_NONBLOCK | O_NOFOLLOW);
    if (fd < 0) return false;
    struct stat st, after;
    BiroHash hash;
    uintptr_t offset = (uintptr_t)lang - (uintptr_t)info.dli_fbase;
    bool ok = !fstat(fd, &st) && S_ISREG(st.st_mode) &&
              st.st_size > 0 && st.st_size <= 64 * 1024 * 1024 &&
              biro_mapped(lang, &st) && biro_begin(&hash) &&
              biro_add(&hash, &offset, sizeof offset);
    uint8_t chunk[32768];
    off_t left = ok ? st.st_size : 0;
    while (left > 0) {
        ssize_t n = read(fd, chunk, sizeof chunk);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0 || n > left || !biro_add(&hash, chunk, (uint32_t)n)) {
            ok = false;
            break;
        }
        left -= n;
    }
#ifdef __APPLE__
    const struct timespec *stamp = &st.st_ctimespec, *end = &after.st_ctimespec;
#else
    const struct timespec *stamp = &st.st_ctim, *end = &after.st_ctim;
#endif
    ok = ok && !fstat(fd, &after) && st.st_size == after.st_size &&
         stamp->tv_sec == end->tv_sec && stamp->tv_nsec == end->tv_nsec;
    close(fd);
    if (!ok || !biro_end(digest, &hash)) return false;
    memcpy(cached, digest, 32);
    last = lang;
    return true;
}

static bool biro_identity(const TSLanguage *lang, const char *src, uint32_t len,
                          uint8_t key[32]) {
    static const char domain[] = "biro/ts-0.27.2/analysis-v1/" BIRO_FORMAT;
    BiroHash hash;
    uint8_t parser[32];
    return biro_parser(lang, parser) && biro_begin(&hash) &&
           biro_add(&hash, domain, sizeof domain) && biro_add(&hash, parser, 32) &&
           biro_add(&hash, src, len) && biro_end(key, &hash);
}

static bool biro_checksum(const uint8_t key[32], const uint8_t *data, size_t size,
                          uint8_t out[32]) {
    BiroHash hash;
    return biro_begin(&hash) && biro_add(&hash, key, 32) &&
           biro_add(&hash, data, (uint32_t)size) && biro_end(out, &hash);
}

static bool biro_analyze(TSQuery *q, unsigned *error, const char *src, uint32_t len) {
    uint8_t key[32];
    if (biro_document_dir < 0) biro_document_dir = biro_dir();
    int dir = biro_document_dir;
    if (dir < 0 || !biro_identity(q->language, src, len, key))
        return ts_query__analyze_patterns(q, error);

    static const char hex[] = "0123456789abcdef";
    char name[65];
    for (unsigned i = 0; i < 32; i++) {
        name[2 * i] = hex[key[i] >> 4];
        name[2 * i + 1] = hex[key[i] & 15];
    }
    name[64] = 0;
    size_t size;
    uint8_t *record = biro_read(dir, name, &size);
    uint8_t check[32];
    bool hit = record && size > 32 && biro_checksum(key, record + 32, size - 32, check)
               && !memcmp(record, check, 32) && biro_restore(q, record + 32, size - 32);
    free(record);
    bool valid = hit || ts_query__analyze_patterns(q, error);
    if (valid && !hit) {
        uint8_t *payload = biro_encode(q, &size);
        if (payload) {
            record = malloc(32 + size);
            if (record && biro_checksum(key, payload, size, record)) {
                memcpy(record + 32, payload, size);
                biro_write(dir, name, record, size + 32);
            }
            free(record);
            free(payload);
        }
    }
    return valid;
}
