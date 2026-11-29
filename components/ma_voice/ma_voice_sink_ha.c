/*
 * ma_voice_sink_t over the Home Assistant WebSocket: handler byte plus 16 kHz s16le PCM per frame,
 * and the 1-byte end frame (VOX-03). Frames that arrive before the run-start event has told us the
 * handler id wait in a 1 s ring in PSRAM; overflow drops the oldest samples and counts them.
 * Everything runs on the service task.
 */
#include <string.h>

#include "esp_heap_caps.h"
#include "esp_log.h"
#include "ma_ha_link.h"
#include "ma_voice_priv.h"

static const char *TAG = "ma_voice_sink";

#define PRE_SAMPLES MA_VOICE_RATE  /* 1 s */

static struct {
    bool active;
    uint32_t turn;
    uint32_t handler_turn;
    uint8_t handler;
    bool have_handler;
    bool end_pending;
    int16_t *ring;
    size_t head;
    size_t count;
    uint32_t dropped;
} s;

static void ring_clear(void)
{
    if (s.ring != NULL) {
        memset(s.ring, 0, PRE_SAMPLES * sizeof(int16_t));  /* no audio is kept after a turn */
    }
    s.head = 0;
    s.count = 0;
}

static void ring_push(const int16_t *pcm, size_t n)
{
    if (s.ring == NULL || n > PRE_SAMPLES) {
        s.dropped += (uint32_t)n;
        return;
    }
    size_t room = PRE_SAMPLES - s.count;
    if (n > room) {
        size_t drop = n - room;
        s.head = (s.head + drop) % PRE_SAMPLES;
        s.count -= drop;
        s.dropped += (uint32_t)drop;
    }
    size_t tail = (s.head + s.count) % PRE_SAMPLES;
    size_t first = PRE_SAMPLES - tail;
    if (first > n) {
        first = n;
    }
    memcpy(s.ring + tail, pcm, first * sizeof(int16_t));
    memcpy(s.ring, pcm + first, (n - first) * sizeof(int16_t));
    s.count += n;
}

static int ring_flush(void)
{
    int rc = 0;
    while (s.count > 0) {
        size_t chunk = PRE_SAMPLES - s.head;
        if (chunk > s.count) {
            chunk = s.count;
        }
        if (chunk > MA_VOICE_FRAME_SAMPLES) {
            chunk = MA_VOICE_FRAME_SAMPLES;
        }
        if (ma_ha_link_send_audio(s.handler, s.ring + s.head, chunk) != ESP_OK) {
            rc = -1;
        }
        s.head = (s.head + chunk) % PRE_SAMPLES;
        s.count -= chunk;
    }
    return rc;
}

static int sink_begin(void *ctx, uint32_t turn_id, uint32_t sample_rate)
{
    (void)ctx;
    if (sample_rate != MA_VOICE_RATE) {
        return -1;
    }
    ring_clear();
    s.active = true;
    s.turn = turn_id;
    s.end_pending = false;
    s.have_handler = (s.handler_turn == turn_id && s.handler != 0);
    return 0;
}

static int sink_write(void *ctx, const int16_t *pcm, size_t samples)
{
    (void)ctx;
    if (!s.active || pcm == NULL) {
        return -1;
    }
    if (!s.have_handler) {
        ring_push(pcm, samples);
        return 0;
    }
    int rc = ring_flush();
    if (ma_ha_link_send_audio(s.handler, pcm, samples) != ESP_OK) {
        rc = -1;
    }
    return rc;
}

static int sink_end(void *ctx)
{
    (void)ctx;
    if (!s.active) {
        return -1;
    }
    if (!s.have_handler) {
        s.end_pending = true;  /* the handler id has not arrived yet: finish when it does */
        return 0;
    }
    int rc = ring_flush();
    if (ma_ha_link_send_end(s.handler) != ESP_OK) {
        rc = -1;
    }
    s.active = false;
    if (s.dropped != 0) {
        ESP_LOGW(TAG, "dropped %lu pre-run samples", (unsigned long)s.dropped);
    }
    return rc;
}

static int sink_cancel(void *ctx)
{
    (void)ctx;
    s.active = false;
    s.end_pending = false;
    s.have_handler = false;
    ring_clear();
    return 0;
}

static const ma_voice_sink_t s_sink = {
    .name = "ha_ws",
    .ctx = NULL,
    .begin = sink_begin,
    .write = sink_write,
    .end = sink_end,
    .cancel = sink_cancel,
};

esp_err_t ma_voice_sink_ha_init(void)
{
    if (s.ring != NULL) {
        return ESP_OK;
    }
    s.ring = heap_caps_calloc(PRE_SAMPLES, sizeof(int16_t), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (s.ring == NULL) {
        ESP_LOGW(TAG, "no PSRAM ring: audio before the run starts is dropped");
        return ESP_ERR_NO_MEM;
    }
    return ESP_OK;
}

const ma_voice_sink_t *ma_voice_sink_ha(void)
{
    return &s_sink;
}

void ma_voice_sink_ha_set_handler(uint32_t turn_id, uint8_t handler)
{
    s.handler_turn = turn_id;
    s.handler = handler;
    if (handler == 0 || !s.active || s.turn != turn_id || s.have_handler) {
        return;
    }
    s.have_handler = true;
    (void)ring_flush();
    if (s.end_pending) {
        s.end_pending = false;
        (void)ma_ha_link_send_end(s.handler);
        s.active = false;
    }
}

uint32_t ma_voice_sink_ha_dropped(void)
{
    return s.dropped;
}
