// SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
// Coalescing segregated-freelist allocator for wasm32 linear memory (backed by memory.grow).

#include "wasi_api.h"
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#define WASM_PAGE_SIZE 65536U
#define WASM_MAX_PAGES 65535U // keep heap_end < 4 GiB so uint32_t pointers never wrap to 0
#define ALIGN 16U
#define MIN_BLOCK 32U
#define NUM_BINS 64U
#define FLAG_ALLOC 1U
#define FLAG_PREV_ALLOC 2U
#define SIZE_MASK (~(ALIGN - 1U))

typedef struct chunk {
  uint32_t size_flags; // total size (multiple of 16, >= 32) | FLAG_ALLOC | FLAG_PREV_ALLOC
  uint32_t pad;
  struct chunk *next;  // free list links (overlay payload when free)
  struct chunk *prev;
} chunk_t;

// Footer of a free chunk sits in the last 4 bytes of the chunk (at (uint8_t*)c + size - 4).
static inline uint32_t chunk_size(const chunk_t *c) {
  return c->size_flags & SIZE_MASK;
}

static inline uint32_t *chunk_footer(chunk_t *c, uint32_t sz) {
  return (uint32_t *)((uint8_t *)c + sz - 4);
}

static inline chunk_t *chunk_next_phys(chunk_t *c, uint32_t sz) {
  return (chunk_t *)((uint8_t *)c + sz);
}

static inline chunk_t *chunk_prev_phys(chunk_t *c) {
  uint32_t psz = *((uint32_t *)((uint8_t *)c - 4));
  return (chunk_t *)((uint8_t *)c - psz);
}

static chunk_t *bins[NUM_BINS];
static uint64_t bin_mask = 0;
static uint8_t *heap_end = NULL;

static inline uint32_t size_to_bin(uint32_t sz) {
  // Exact 16-byte bins 0..15 for 32..272, then 2 half-power-of-two bins per power of two (16..63).
  if (sz <= 272U)
    return (sz - 32U) >> 4;
  uint32_t lz = (uint32_t)__builtin_clz(sz);
  uint32_t log2sz = 31U - lz; // >= 8 (since sz >= 288)
  uint32_t half = (sz >> (log2sz - 1U)) & 1U;
  uint32_t idx = 16U + ((log2sz - 8U) << 1) + half;
  return idx >= NUM_BINS ? (NUM_BINS - 1U) : idx;
}

static void bin_insert(chunk_t *c, uint32_t sz) {
  uint32_t b = size_to_bin(sz);
  chunk_t *head = bins[b];
  c->prev = NULL;
  c->next = head;
  if (head)
    head->prev = c;
  bins[b] = c;
  bin_mask |= (1ULL << b);
  *chunk_footer(c, sz) = sz;
}

static void bin_remove(chunk_t *c, uint32_t sz) {
  uint32_t b = size_to_bin(sz);
  if (c->prev)
    c->prev->next = c->next;
  else
    bins[b] = c->next;
  if (c->next)
    c->next->prev = c->prev;
  c->next = NULL;
  c->prev = NULL;
  if (!bins[b])
    bin_mask &= ~(1ULL << b);
}

static void set_next_prev_alloc(chunk_t *c, uint32_t sz, int is_alloc) {
  chunk_t *nxt = chunk_next_phys(c, sz);
  if ((uint8_t *)nxt < heap_end) {
    if (is_alloc)
      nxt->size_flags |= FLAG_PREV_ALLOC;
    else
      nxt->size_flags &= ~FLAG_PREV_ALLOC;
  }
}

// Grow wasm linear memory by at least `delta` bytes (clamped below 4 GiB wrap),
// returning the coalesced top-of-heap free chunk (already inserted into bins).
static chunk_t *grow_heap_delta(uint32_t delta) {
  uint32_t cur_pages = (uint32_t)__builtin_wasm_memory_size(0);
  if (cur_pages >= WASM_MAX_PAGES)
    return NULL;
  uint32_t max_add = WASM_MAX_PAGES - cur_pages;

  // If heap_end is not initialized or non-contiguous, we need 16 extra bytes for the epilogue.
  uint32_t extra = (heap_end == (uint8_t *)((uintptr_t)cur_pages * WASM_PAGE_SIZE)) ? 0U : 16U;
  uint64_t req64 = (uint64_t)delta + (uint64_t)extra;
  uint32_t min_pages = (uint32_t)((req64 + WASM_PAGE_SIZE - 1U) / WASM_PAGE_SIZE);
  if (min_pages == 0U)
    min_pages = 1U;
  if (min_pages > max_add)
    return NULL;

  uint32_t pages = min_pages < 16U ? 16U : min_pages;
  if (pages > max_add)
    pages = max_add;

  int prev_pages = __builtin_wasm_memory_grow(0, (int)pages);
  if (prev_pages < 0 && pages > min_pages) {
    pages = min_pages;
    prev_pages = __builtin_wasm_memory_grow(0, (int)pages);
  }
  if (prev_pages < 0)
    return NULL;

  uint8_t *base = (uint8_t *)((uintptr_t)(uint32_t)prev_pages * WASM_PAGE_SIZE);
  uint32_t total = pages * WASM_PAGE_SIZE;
  uint8_t *new_end = base + total;

  chunk_t *c;
  uint32_t sz;
  uint32_t prev_alloc_flag = FLAG_PREV_ALLOC;

  if (heap_end == base) {
    // Contiguous with previous heap end: overwrite the old 16-byte epilogue sentinel.
    chunk_t *ep = (chunk_t *)(heap_end - 16U);
    prev_alloc_flag = ep->size_flags & FLAG_PREV_ALLOC;
    c = ep;
    sz = total;
  } else {
    c = (chunk_t *)base;
    sz = total - 16U;
  }

  heap_end = new_end;
  // Write new epilogue sentinel (allocated, size 16) at the very end.
  chunk_t *new_ep = (chunk_t *)(heap_end - 16U);
  new_ep->size_flags = 16U | FLAG_ALLOC;

  // Coalesce with preceding free block if present.
  if (!(prev_alloc_flag & FLAG_PREV_ALLOC)) {
    chunk_t *prev = chunk_prev_phys(c);
    uint32_t psz = chunk_size(prev);
    bin_remove(prev, psz);
    prev_alloc_flag = prev->size_flags & FLAG_PREV_ALLOC;
    c = prev;
    sz += psz;
  }

  c->size_flags = sz | prev_alloc_flag;
  bin_insert(c, sz);
  set_next_prev_alloc(c, sz, 0);
  return c;
}

static chunk_t *grow_heap(uint32_t need) {
  uint32_t delta = need;
  if (heap_end != NULL) {
    uint32_t cur_pages = (uint32_t)__builtin_wasm_memory_size(0);
    if (heap_end == (uint8_t *)((uintptr_t)cur_pages * WASM_PAGE_SIZE)) {
      chunk_t *ep = (chunk_t *)(heap_end - 16U);
      if (!(ep->size_flags & FLAG_PREV_ALLOC)) {
        chunk_t *prev = chunk_prev_phys(ep);
        uint32_t psz = chunk_size(prev);
        if (psz < need)
          delta = need - psz;
        else
          return prev;
      }
    }
  }
  return grow_heap_delta(delta);
}

static chunk_t *find_fit(uint32_t need) {
  uint32_t start_bin = size_to_bin(need);
  if (start_bin < 16U) {
    if (bins[start_bin])
      return bins[start_bin];
  } else {
    int steps = 0;
    for (chunk_t *c = bins[start_bin]; c && steps < 4; c = c->next, steps++) {
      if (chunk_size(c) >= need)
        return c;
    }
  }
  uint64_t hi_mask = (start_bin + 1U < NUM_BINS) ? (bin_mask & (~0ULL << (start_bin + 1U))) : 0ULL;
  if (hi_mask != 0ULL) {
    uint32_t b = (uint32_t)__builtin_ctzll(hi_mask);
    return bins[b];
  }
  return NULL;
}

static void *alloc_chunk(uint32_t need) {
  chunk_t *c = find_fit(need);
  if (!c) {
    c = grow_heap(need);
    if (!c || chunk_size(c) < need) {
      *__llvm_libc_errno() = WASI_ENOMEM;
      return NULL;
    }
  }
  uint32_t sz = chunk_size(c);
  uint32_t prev_flag = c->size_flags & FLAG_PREV_ALLOC;
  bin_remove(c, sz);

  if (sz - need >= MIN_BLOCK) {
    c->size_flags = need | prev_flag | FLAG_ALLOC;
    chunk_t *rem = chunk_next_phys(c, need);
    uint32_t rem_sz = sz - need;
    rem->size_flags = rem_sz | FLAG_PREV_ALLOC;
    bin_insert(rem, rem_sz);
    set_next_prev_alloc(rem, rem_sz, 0);
  } else {
    c->size_flags = sz | prev_flag | FLAG_ALLOC;
    set_next_prev_alloc(c, sz, 1);
  }
  return (uint8_t *)c + 16U;
}

static uint32_t round_req(size_t n) {
  if (n > 0xEFFF0000U)
    return 0;
  uint32_t total = ((uint32_t)n + 16U + (ALIGN - 1U)) & SIZE_MASK;
  return total < MIN_BLOCK ? MIN_BLOCK : total;
}

void *malloc(size_t n) {
  uint32_t need = round_req(n);
  if (need == 0) {
    *__llvm_libc_errno() = WASI_ENOMEM;
    return NULL;
  }
  return alloc_chunk(need);
}

void free(void *p) {
  if (!p)
    return;
  chunk_t *c = (chunk_t *)((uint8_t *)p - 16U);
  uint32_t sz = chunk_size(c);
  uint32_t prev_flag = c->size_flags & FLAG_PREV_ALLOC;

  // Coalesce with previous physical block if free.
  if (!(prev_flag & FLAG_PREV_ALLOC)) {
    chunk_t *prev = chunk_prev_phys(c);
    uint32_t psz = chunk_size(prev);
    bin_remove(prev, psz);
    prev_flag = prev->size_flags & FLAG_PREV_ALLOC;
    c = prev;
    sz += psz;
  }

  // Coalesce with next physical block if free.
  chunk_t *nxt = chunk_next_phys(c, sz);
  if ((uint8_t *)nxt < heap_end && !(nxt->size_flags & FLAG_ALLOC)) {
    uint32_t nsz = chunk_size(nxt);
    bin_remove(nxt, nsz);
    sz += nsz;
  }

  c->size_flags = sz | prev_flag;
  bin_insert(c, sz);
  set_next_prev_alloc(c, sz, 0);
}

void *calloc(size_t nmemb, size_t size) {
  if (nmemb != 0 && size > 0xEFFF0000U / nmemb) {
    *__llvm_libc_errno() = WASI_ENOMEM;
    return NULL;
  }
  size_t total = nmemb * size;
  void *p = malloc(total);
  if (p)
    memset(p, 0, total);
  return p;
}

void *realloc(void *p, size_t n) {
  if (!p)
    return malloc(n);
  if (n == 0) {
    free(p);
    return NULL;
  }
  chunk_t *c = (chunk_t *)((uint8_t *)p - 16U);
  uint32_t cur_sz = chunk_size(c);
  uint32_t need = round_req(n);
  if (need == 0) {
    *__llvm_libc_errno() = WASI_ENOMEM;
    return NULL;
  }
  if (need <= cur_sz) {
    if (cur_sz - need >= MIN_BLOCK) {
      uint32_t prev_flag = c->size_flags & FLAG_PREV_ALLOC;
      c->size_flags = need | prev_flag | FLAG_ALLOC;
      chunk_t *rem = chunk_next_phys(c, need);
      uint32_t rem_sz = cur_sz - need;
      rem->size_flags = rem_sz | FLAG_PREV_ALLOC | FLAG_ALLOC;
      free((uint8_t *)rem + 16U);
    }
    return p;
  }

  // Check next physical block; if c (or c + trailing free block) is at the top of the heap,
  // grow linear memory in-place by just the deficit instead of copying to a second buffer.
  chunk_t *nxt = chunk_next_phys(c, cur_sz);
  if (heap_end != NULL) {
    if ((uint8_t *)nxt == heap_end - 16U) {
      grow_heap_delta(need - cur_sz);
    } else if ((uint8_t *)nxt < heap_end && !(nxt->size_flags & FLAG_ALLOC)) {
      uint32_t nsz = chunk_size(nxt);
      if (cur_sz + nsz < need && (uint8_t *)chunk_next_phys(nxt, nsz) == heap_end - 16U) {
        grow_heap_delta(need - (cur_sz + nsz));
      }
    }
  }

  // Try in-place expansion into next free block.
  nxt = chunk_next_phys(c, cur_sz);
  if ((uint8_t *)nxt < heap_end && !(nxt->size_flags & FLAG_ALLOC)) {
    uint32_t nsz = chunk_size(nxt);
    if (cur_sz + nsz >= need) {
      bin_remove(nxt, nsz);
      uint32_t combined = cur_sz + nsz;
      uint32_t prev_flag = c->size_flags & FLAG_PREV_ALLOC;
      if (combined - need >= MIN_BLOCK) {
        c->size_flags = need | prev_flag | FLAG_ALLOC;
        chunk_t *rem = chunk_next_phys(c, need);
        uint32_t rem_sz = combined - need;
        rem->size_flags = rem_sz | FLAG_PREV_ALLOC;
        bin_insert(rem, rem_sz);
        set_next_prev_alloc(rem, rem_sz, 0);
      } else {
        c->size_flags = combined | prev_flag | FLAG_ALLOC;
        set_next_prev_alloc(c, combined, 1);
      }
      return p;
    }
  }
  void *np = alloc_chunk(need);
  if (!np)
    return NULL;
  memcpy(np, p, cur_sz - 16U);
  free(p);
  return np;
}

size_t malloc_usable_size(void *p) {
  if (!p)
    return 0;
  chunk_t *c = (chunk_t *)((uint8_t *)p - 16U);
  return (size_t)(chunk_size(c) - 16U);
}

void *aligned_alloc(size_t alignment, size_t size) {
  if (alignment == 0 || (alignment & (alignment - 1U)) != 0) {
    *__llvm_libc_errno() = WASI_EINVAL;
    return NULL;
  }
  if (alignment <= ALIGN)
    return malloc(size);
  uint32_t align = (uint32_t)alignment;
  uint32_t body = round_req(size);
  if (body == 0 || body > 0xEFFF0000U - align - MIN_BLOCK) {
    *__llvm_libc_errno() = WASI_ENOMEM;
    return NULL;
  }
  // Allocate enough space to find an aligned payload with at least MIN_BLOCK prefix if unaligned.
  uint32_t over = body + align + MIN_BLOCK;
  void *raw = alloc_chunk(over);
  if (!raw)
    return NULL;

  uintptr_t addr = (uintptr_t)raw;
  uintptr_t aligned = (addr + (align - 1U)) & ~(uintptr_t)(align - 1U);
  if (aligned != addr && aligned - addr < MIN_BLOCK)
    aligned += align;

  chunk_t *c = (chunk_t *)((uint8_t *)raw - 16U);
  uint32_t total_sz = chunk_size(c);
  uint32_t prev_flag = c->size_flags & FLAG_PREV_ALLOC;

  chunk_t *target = (chunk_t *)(aligned - 16U);
  uint32_t prefix_sz = (uint32_t)((uint8_t *)target - (uint8_t *)c);
  uint32_t after_prefix_sz = total_sz - prefix_sz;

  if (prefix_sz > 0) {
    // Release prefix chunk before `target`.
    c->size_flags = prefix_sz | prev_flag | FLAG_ALLOC;
    target->size_flags = after_prefix_sz | FLAG_PREV_ALLOC | FLAG_ALLOC;
    free((uint8_t *)c + 16U);
  }
  // Trim trailing excess back into the free list.
  if (after_prefix_sz - body >= MIN_BLOCK) {
    uint32_t t_prev = target->size_flags & FLAG_PREV_ALLOC;
    target->size_flags = body | t_prev | FLAG_ALLOC;
    chunk_t *tail = chunk_next_phys(target, body);
    uint32_t tail_sz = after_prefix_sz - body;
    tail->size_flags = tail_sz | FLAG_PREV_ALLOC | FLAG_ALLOC;
    free((uint8_t *)tail + 16U);
  }
  return (void *)aligned;
}

int posix_memalign(void **memptr, size_t alignment, size_t size) {
  if (alignment < sizeof(void *) || (alignment & (alignment - 1U)) != 0)
    return WASI_EINVAL;
  void *p = aligned_alloc(alignment, size);
  if (!p)
    return WASI_ENOMEM;
  *memptr = p;
  return 0;
}
