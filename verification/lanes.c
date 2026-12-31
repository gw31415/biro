// Linux test driver for lanes.py. Count actual parses, not scheduled jobs.
#include <inttypes.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <tree_sitter/api.h>

extern int64_t biro_tokens(const uint8_t *, uint64_t, const uint8_t *, uint64_t,
                           const uint8_t *, uint64_t, uint32_t *, uint64_t, uint64_t);
extern TSTree *__real_ts_parser_parse_with_options(TSParser *, const TSTree *, TSInput,
                                                   TSParseOptions);

enum { blocks = 256 };
static pthread_t owner;
static atomic_uint seen[blocks], workers;

TSTree *__wrap_ts_parser_parse_with_options(TSParser *parser, const TSTree *old,
                                          TSInput input, TSParseOptions opts) {
    uint32_t count;
    const TSRange *ranges = ts_parser_included_ranges(parser, &count);
    // Each quote spans three lines separated by excluded quote markers.
    if (count == 3) {
        unsigned row = ranges[0].start_point.row;
        if (old || row % 4 || row / 4 >= blocks) abort();
        seen[row / 4]++;
        if (!pthread_equal(owner, pthread_self())) workers++;
    }
    return __real_ts_parser_parse_with_options(parser, old, input, opts);
}

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    owner = pthread_self();
    static const uint8_t lang[] = "markdown", name[] = "stdin";
    static char input[blocks * 80];
    static uint32_t output[6 * sizeof input];
    size_t len = 0;
    for (int i = 0; i < blocks; i++) {
        int n = snprintf(input + len, sizeof input - len,
                         "> **Section %d**\n> test *text* %d\n> `value%d`\n\n", i, i, i);
        if (n < 0 || (size_t)n >= sizeof input - len) return 2;
        len += n;
    }
    int64_t words = biro_tokens(lang, sizeof lang - 1, name, sizeof name - 1,
                                (const uint8_t *)input, len, output,
                                sizeof output / sizeof *output, 1);
    fprintf(stderr, "%s: words=%" PRId64 ", worker parses=%u\n", argv[1], words,
            atomic_load(&workers));
    if (words <= 0 || (workers > 0) != (strcmp(argv[1], "parallel") == 0)) return 1;
    for (int i = 0; i < blocks; i++) {
        if (seen[i] != 1) {
            fprintf(stderr, "quote %d parsed %u times\n", i, atomic_load(&seen[i]));
            return 1;
        }
    }
    return fwrite(output, sizeof *output, words, stdout) != (size_t)words;
}
