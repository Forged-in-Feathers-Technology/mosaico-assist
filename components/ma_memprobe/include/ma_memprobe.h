/*
 * ma_memprobe: heap marks for the memory baseline (FND-05).
 *
 * ma_mem_mark() prints exactly one log line:
 *
 *   MAMEM seq=<n> t_us=<n> label=<name> int_free=<n> int_largest=<n> dma_free=<n>
 *         dma_largest=<n> psram_free=<n>          (one line; wrapped here)
 *
 * tools/ci/parse_mem.py reads it. The field order is part of the contract.
 */
#pragma once

#ifdef __cplusplus
extern "C" {
#endif

/**
 * Record and print the current heap state under `label`.
 *
 * Fields (bytes): internal free and largest free block; free and largest free block of
 * memory that is both DMA-capable and internal (MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL);
 * free PSRAM. `seq` counts marks from 0 in this boot; `t_us` is esp_timer time.
 *
 * `label` may use letters, digits, dots and underscores; any other character is
 * recorded as '_', and a NULL or empty label is recorded as `unnamed`. Longer than 31
 * characters is cut. Allocates nothing. Not for interrupt context. Safe from several tasks.
 */
void ma_mem_mark(const char *label);

/**
 * Print the last 48 records once more, 10 s after boot (at once when that time has
 * passed), from the esp_timer task. For hosts that attached to the log late. Later calls
 * do nothing. The replayed lines are identical to the originals, so the parser drops them
 * by `seq`. This call allocates the timer, so make it after the marks that matter.
 */
void ma_mem_replay(void);

#ifdef __cplusplus
}
#endif
