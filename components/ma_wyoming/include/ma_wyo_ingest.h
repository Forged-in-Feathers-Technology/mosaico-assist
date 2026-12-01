// SPDX-License-Identifier: Apache-2.0
/*
 * Announcement pool (plan 04-02): two slots of PCM held in caller memory, filled at LAN speed.
 *
 * Why: Home Assistant drops a satellite that stops reading its socket (RESEARCH Pattern 2), so
 * announcement audio must be copied in as fast as it arrives, with no back-pressure from playback.
 * An announcement is held whole until playback, so it can wait for a voice turn to end (D-02).
 * At most two are held: one playing or waiting plus one waiting. A third begin drops the oldest
 * waiting one and never the one playing. No allocation; PSRAM slot memory is the caller's.
 *
 * Only 22050 Hz (any rate > 0), 16-bit, mono is accepted; anything else is refused.
 * Not thread-safe: the caller serialises (one lock around the pool, plan 04-13).
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef enum { MA_WYO_SLOT_FREE = 0, MA_WYO_SLOT_FILLING, MA_WYO_SLOT_READY, MA_WYO_SLOT_PLAYING } ma_wyo_slot_state_t;

typedef struct {
    ma_wyo_slot_state_t state;
    uint32_t id;      /* announcement id, 0 until the slot is READY */
    uint32_t rate;
    size_t samples;   /* samples stored */
    size_t read_pos;
} ma_wyo_slot_t;

typedef struct {
    int16_t *mem[2];
    size_t cap_samples;
    ma_wyo_slot_t slot[2];
    int open;            /* index of the FILLING slot, -1 when none or when begin was refused */
    uint32_t next_id;
    bool has_pending;    /* an odd trailing byte of the last write */
    uint8_t pending;
    uint32_t dropped_samples;       /* samples beyond the slot cap, read and dropped */
    uint32_t dropped_announcements; /* waiting announcements displaced by a newer one */
    uint32_t refused_format;        /* begin refused: not 16-bit mono, or rate 0 */
    uint32_t refused_busy;          /* begin refused: no slot could be freed */
} ma_wyo_ingest_t;

void ma_wyo_ingest_init(ma_wyo_ingest_t *p, int16_t *slot_mem[2], size_t cap_samples);

/* Open an announcement. Returns the slot index (0 or 1), or -1 when refused (counted). An open
 * announcement that never ended is aborted first. */
int32_t ma_wyo_ingest_begin(ma_wyo_ingest_t *p, uint32_t rate, uint8_t width, uint8_t channels);

/* Copy PCM (s16le) into the open slot; bytes beyond the cap are counted and dropped. Ignored when
 * no announcement is open. */
void ma_wyo_ingest_write(ma_wyo_ingest_t *p, const uint8_t *pcm, size_t bytes);

/* Close the open announcement: it becomes READY and gets an id (monotonic from 1). 0 when nothing
 * is open. */
uint32_t ma_wyo_ingest_end(ma_wyo_ingest_t *p);

/* Copy up to `samples` samples of announcement `id` into `out`. The first read marks it PLAYING.
 * Returns the number copied, 0 at the end or for an unknown id. */
size_t ma_wyo_ingest_read(ma_wyo_ingest_t *p, uint32_t id, int16_t *out, size_t samples);

/* Free the slot of announcement `id` (after playback, or when it is discarded). */
void ma_wyo_ingest_release(ma_wyo_ingest_t *p, uint32_t id);

/* The connection was lost mid-announcement: free the open slot, no id is issued. */
void ma_wyo_ingest_abort(ma_wyo_ingest_t *p);
