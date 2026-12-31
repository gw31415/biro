// Optional GNU ld --wrap instrumentation in the standalone experiment.
// The measured call is the real Tree-sitter query compiler, unchanged.
#include <stdint.h>
#include <stdio.h>
#include <time.h>
#include <stdlib.h>
typedef struct TSLanguage TSLanguage;
typedef struct TSQuery TSQuery;
extern TSQuery *__real_ts_query_new(const TSLanguage *, const char *, uint32_t, uint32_t *, int *);
extern const char *ts_language_name(const TSLanguage *);
static int64_t ns(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}
static int trace;
__attribute__((constructor)) static void enable_trace(void) {
    trace = getenv("BIRO_QUERY_TRACE") != NULL;
}
void mark_phase(int n) {
    if (trace) fprintf(stderr, "doc %d %ld\n", n, (long)ns());
}
TSQuery *__wrap_ts_query_new(const TSLanguage *language, const char *source,
                             uint32_t len, uint32_t *offset, int *error) {
    if (!trace) return __real_ts_query_new(language, source, len, offset, error);
    int64_t begin = ns();
    TSQuery *query = __real_ts_query_new(language, source, len, offset, error);
    int64_t finish = ns();
    const char *name = ts_language_name(language);
    fprintf(stderr, "query %s %u %ld %ld %d\n", name ? name : "-", len, (long)begin, (long)finish, query != NULL);
    return query;
}
