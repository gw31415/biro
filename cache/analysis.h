// Included by Tree-sitter 0.27.2 query.c. The caller verifies cache identity
// and checksum. Payload: three LE u32 counts, one flag byte per step and per
// pattern, then strictly increasing LE u16 repetition symbols.
#include <stdlib.h>

static uint32_t biro_count(const uint8_t *p) {
  return (uint32_t)p[0] | (uint32_t)p[1] << 8 |
         (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static void biro_put_count(uint8_t *p, uint32_t n) {
  for (unsigned i = 0; i < 4; i++) p[i] = (uint8_t)(n >> (8 * i));
}

static size_t biro_analysis_size(const TSQuery *q, uint32_t repeats) {
  uint64_t size = 12ULL + q->steps.size + q->patterns.size + 2ULL * repeats;
  return size <= 1048576 ? (size_t)size : 0;
}

static uint8_t *biro_encode(const TSQuery *q, size_t *len) {
  *len = 0;
  uint32_t repeats = q->repeat_symbols_with_rootless_patterns.size;
  size_t size = biro_analysis_size(q, repeats);
  if (!size) return NULL;
  uint8_t *buf = malloc(size);
  if (!buf) return NULL;
  biro_put_count(buf, q->steps.size);
  biro_put_count(buf + 4, q->patterns.size);
  biro_put_count(buf + 8, repeats);
  uint8_t *p = buf + 12;
  for (uint32_t i = 0; i < q->steps.size; i++) {
    const QueryStep *step = array_get(&q->steps, i);
    *p++ = step->contains_captures | (step->parent_pattern_guaranteed << 1) |
           (step->root_pattern_guaranteed << 2);
  }
  for (uint32_t i = 0; i < q->patterns.size; i++)
    *p++ = array_get(&q->patterns, i)->is_non_local;
  for (uint32_t i = 0; i < repeats; i++) {
    TSSymbol sym = *array_get(&q->repeat_symbols_with_rootless_patterns, i);
    *p++ = (uint8_t)sym;
    *p++ = (uint8_t)(sym >> 8);
  }
  *len = size;
  return buf;
}

static bool biro_restore(TSQuery *q, const uint8_t *buf, size_t len) {
  if (!buf || len < 12 || biro_count(buf) != q->steps.size ||
      biro_count(buf + 4) != q->patterns.size) return false;
  uint32_t repeats = biro_count(buf + 8);
  if (len != biro_analysis_size(q, repeats) || repeats > UINT16_MAX) return false;

  const uint8_t *steps = buf + 12;
  const uint8_t *patterns = steps + q->steps.size;
  const uint8_t *symbols = patterns + q->patterns.size;
  for (uint32_t i = 0; i < q->steps.size; i++)
    if (steps[i] > 7) return false;
  bool non_local = false;
  for (uint32_t i = 0; i < q->patterns.size; i++) {
    if (patterns[i] > 1) return false;
    non_local |= patterns[i] != 0;
  }
  if (non_local != (repeats != 0)) return false;
  TSSymbol prev = 0;
  for (uint32_t i = 0; i < repeats; i++) {
    TSSymbol sym = symbols[2*i] | (symbols[2*i + 1] << 8);
    if (sym <= prev || sym < q->language->token_count ||
        sym >= q->language->symbol_count) return false;
    TSSymbolMetadata meta = ts_language_symbol_metadata(q->language, sym);
    if (meta.visible || meta.named) return false;
    prev = sym;
  }

  // No writes to the parsed query until the entire payload has passed.
  array_reserve(&q->repeat_symbols_with_rootless_patterns, repeats);
  q->repeat_symbols_with_rootless_patterns.size = 0;
  for (uint32_t i = 0; i < repeats; i++) {
    TSSymbol sym = symbols[2*i] | (symbols[2*i + 1] << 8);
    array_push(&q->repeat_symbols_with_rootless_patterns, sym);
  }
  for (uint32_t i = 0; i < q->steps.size; i++) {
    QueryStep *step = array_get(&q->steps, i);
    step->contains_captures = (steps[i] & 1) != 0;
    step->parent_pattern_guaranteed = (steps[i] & 2) != 0;
    step->root_pattern_guaranteed = (steps[i] & 4) != 0;
  }
  for (uint32_t i = 0; i < q->patterns.size; i++)
    array_get(&q->patterns, i)->is_non_local = patterns[i] != 0;
  return true;
}
