/*
 * ma_tone: the three device tones, synthesised in code (D-18, zero flash), pure C, no IDF header.
 *
 *   MA_TONE_LISTEN  sine 523 Hz 70 ms then 784 Hz 90 ms (rising, 160 ms)
 *   MA_TONE_END     sine 784 Hz 60 ms then 523 Hz 80 ms (falling, 140 ms)
 *   MA_TONE_ERROR   triangle 330 Hz 240 ms (low; a triangle is audible on the small speaker)
 *
 * Every note has an 8 ms linear attack and a 16 ms linear release, so no note clicks; the peak is
 * 0.25 of full scale (8191) before the user volume, which the mixer applies. Output is mono s16.
 * All frequencies are discretionary and tuned on the board.
 */
#pragma once

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum { MA_TONE_LISTEN = 0, MA_TONE_END = 1, MA_TONE_ERROR = 2 } ma_tone_id_t;

/** Samples in the tone at `rate` Hz (2560, 2240 and 3840 at 16 kHz); 0 for an unknown id or rate 0. */
size_t ma_tone_samples(ma_tone_id_t id, uint32_t rate);

/**
 * Render the whole tone into `out`. Returns the sample count, or 0 (and writes nothing) when
 * `cap_samples` is smaller than ma_tone_samples(id, rate) or the id or rate is invalid.
 */
size_t ma_tone_render(int16_t *out, size_t cap_samples, ma_tone_id_t id, uint32_t rate);

#ifdef __cplusplus
}
#endif
