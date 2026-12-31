// Standalone differential probe, compiled twice by prefilter.py.
#include "lib.c"
#include "analysis.h"
#include <dlfcn.h>
#include <time.h>

int main(int argc, char **argv) {
  if (argc != 4) return 1;
  void *parser = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
  if (!parser) { fprintf(stderr, "%s\n", dlerror()); return 1; }
  const TSLanguage *(*grammar)(void) = dlsym(parser, argv[2]);
  if (!grammar) { fprintf(stderr, "%s\n", dlerror()); return 1; }
  const TSLanguage *lang = grammar();
  uint32_t len = strtoul(argv[3], NULL, 10);
  char *source = malloc((size_t)len + 1);
  if (!source || fread(source, 1, len, stdin) != len) return 1;
  source[len] = 0;
  uint32_t offset = 0;
  TSQueryError error;
  clock_t start = clock();
  TSQuery *q = ts_query_new(lang, source, len, &offset, &error);
  fprintf(stderr, "%.6f\n", (clock() - start) * 1000.0 / CLOCKS_PER_SEC);
  if (!q) {
    printf("error %d %u\n", error, offset);
  } else {
    size_t size;
    uint8_t *bytes = biro_encode(q, &size);
    if (!bytes || fwrite(bytes, 1, size, stdout) != size) return 1;
    free(bytes);
    ts_query_delete(q);
  }
  free(source);
  dlclose(parser);
  return 0;
}
