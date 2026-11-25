/* Host stand-in for the IDF header, only what ma_memprobe.c uses (tools/ci/memprobe_host).
 * The capability values are the real ones from esp_heap_caps.h. The numbers returned encode
 * the question asked, so a test can tell which capabilities a call named:
 *   free size    = 1000000 + caps
 *   largest block = 2000000 + caps */
#pragma once
#include <stddef.h>
#include <stdint.h>

#define MALLOC_CAP_DMA      (1u << 3)
#define MALLOC_CAP_SPIRAM   (1u << 10)
#define MALLOC_CAP_INTERNAL (1u << 11)

static inline size_t heap_caps_get_free_size(uint32_t caps) { return 1000000u + caps; }
static inline size_t heap_caps_get_largest_free_block(uint32_t caps) { return 2000000u + caps; }
