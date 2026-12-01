// SPDX-License-Identifier: Apache-2.0
/* Announcement pool (plan 04-02). See ma_wyo_ingest.h. */
#include "ma_wyo_ingest.h"

#include <string.h>

void ma_wyo_ingest_init(ma_wyo_ingest_t *p, int16_t *slot_mem[2], size_t cap_samples)
{
    memset(p, 0, sizeof *p);
    p->mem[0] = slot_mem[0];
    p->mem[1] = slot_mem[1];
    p->cap_samples = cap_samples;
    p->open = -1;
    p->next_id = 1;
}

void ma_wyo_ingest_abort(ma_wyo_ingest_t *p)
{
    if (p->open >= 0) {
        memset(&p->slot[p->open], 0, sizeof p->slot[p->open]);
    }
    p->open = -1;
    p->has_pending = false;
}

int32_t ma_wyo_ingest_begin(ma_wyo_ingest_t *p, uint32_t rate, uint8_t width, uint8_t channels)
{
    ma_wyo_ingest_abort(p);
    if (rate == 0 || width != 2 || channels != 1) {
        p->refused_format++;
        return -1;
    }
    int pick = -1;
    for (int k = 0; k < 2 && pick < 0; k++) {
        if (p->slot[k].state == MA_WYO_SLOT_FREE) {
            pick = k;
        }
    }
    if (pick < 0) {
        /* drop the oldest waiting announcement; the one playing is never displaced */
        for (int k = 0; k < 2; k++) {
            if (p->slot[k].state == MA_WYO_SLOT_READY && (pick < 0 || p->slot[k].id < p->slot[pick].id)) {
                pick = k;
            }
        }
        if (pick < 0) {
            p->refused_busy++;
            return -1;
        }
        p->dropped_announcements++;
    }
    memset(&p->slot[pick], 0, sizeof p->slot[pick]);
    p->slot[pick].state = MA_WYO_SLOT_FILLING;
    p->slot[pick].rate = rate;
    p->open = pick;
    p->has_pending = false;
    return pick;
}

static void put_sample(ma_wyo_ingest_t *p, ma_wyo_slot_t *s, uint8_t lo, uint8_t hi)
{
    if (s->samples < p->cap_samples) {
        p->mem[s - p->slot][s->samples++] = (int16_t)(uint16_t)((unsigned)lo | ((unsigned)hi << 8));
    } else {
        p->dropped_samples++;
    }
}

void ma_wyo_ingest_write(ma_wyo_ingest_t *p, const uint8_t *pcm, size_t bytes)
{
    if (p->open < 0 || pcm == NULL) {
        return;
    }
    ma_wyo_slot_t *s = &p->slot[p->open];
    size_t i = 0;
    if (p->has_pending && bytes > 0) {
        put_sample(p, s, p->pending, pcm[0]);
        p->has_pending = false;
        i = 1;
    }
    for (; i + 1 < bytes; i += 2) {
        put_sample(p, s, pcm[i], pcm[i + 1]);
    }
    if (i < bytes) {
        p->pending = pcm[i];
        p->has_pending = true;
    }
}

uint32_t ma_wyo_ingest_end(ma_wyo_ingest_t *p)
{
    if (p->open < 0) {
        return 0;
    }
    ma_wyo_slot_t *s = &p->slot[p->open];
    s->state = MA_WYO_SLOT_READY;
    s->id = p->next_id++;
    s->read_pos = 0;
    p->open = -1;
    p->has_pending = false; /* an odd trailing byte is not a sample */
    return s->id;
}

static ma_wyo_slot_t *find(ma_wyo_ingest_t *p, uint32_t id)
{
    for (int k = 0; id != 0 && k < 2; k++) {
        if ((p->slot[k].state == MA_WYO_SLOT_READY || p->slot[k].state == MA_WYO_SLOT_PLAYING) &&
            p->slot[k].id == id) {
            return &p->slot[k];
        }
    }
    return NULL;
}

size_t ma_wyo_ingest_read(ma_wyo_ingest_t *p, uint32_t id, int16_t *out, size_t samples)
{
    ma_wyo_slot_t *s = find(p, id);
    if (s == NULL || out == NULL) {
        return 0;
    }
    s->state = MA_WYO_SLOT_PLAYING;
    size_t n = s->samples - s->read_pos;
    if (n > samples) {
        n = samples;
    }
    memcpy(out, p->mem[s - p->slot] + s->read_pos, n * sizeof(int16_t));
    s->read_pos += n;
    return n;
}

void ma_wyo_ingest_release(ma_wyo_ingest_t *p, uint32_t id)
{
    ma_wyo_slot_t *s = find(p, id);
    if (s != NULL) {
        memset(s, 0, sizeof *s);
    }
}
