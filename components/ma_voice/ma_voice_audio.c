/*
 * ma_voice audio path: one mixer track and one player created once at start, tones rendered into
 * the same track, and a capture subscriber that exists only between OPEN_CAPTURE and CLOSE_CAPTURE
 * of a turn the user started (VOX-02, T-02-25). Called from the service task only, except the
 * player event callback.
 */
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>

#include "audio_hub.h"
#include "audio_playback.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "ma_memprobe.h"
#include "ma_voice_priv.h"

static const char *TAG = "ma_voice_audio";

#define WRITE_CHUNK_BYTES 2048
#define WRITE_STALL_MS    600   /* give up on a track that takes no data for this long */

static audio_mixer_track_handle_t s_track;
static audio_playback_handle_t s_player;
static audio_capture_sub_handle_t s_sub;
static uint32_t s_rate;
static uint8_t s_channels;
static int16_t *s_tone_buf;
static size_t s_tone_cap_frames;
static void (*s_player_cb)(ma_vplay_evt_t evt);
static atomic_bool s_abort;

static int16_t s_cap_buf[MA_VOICE_FRAME_SAMPLES];
static size_t s_cap_have;  /* bytes of a partial frame in s_cap_buf */

/* Queue bytes to the track. Returns false when the track took no data for WRITE_STALL_MS. */
static bool track_write_all(const uint8_t *p, size_t bytes)
{
    TickType_t stall = 0;
    while (bytes > 0) {
        size_t chunk = bytes > WRITE_CHUNK_BYTES ? WRITE_CHUNK_BYTES : bytes;
        size_t w = audio_mixer_track_write(s_track, p, chunk);
        if (w == 0) {
            if (stall == 0) {
                stall = xTaskGetTickCount();
            } else if ((xTaskGetTickCount() - stall) >= pdMS_TO_TICKS(WRITE_STALL_MS)) {
                return false;
            }
            vTaskDelay(1);
            continue;
        }
        stall = 0;
        p += w;
        bytes -= w;
    }
    return true;
}

/* The player's PCM sink: decoded audio at the track format goes into the mixer track. */
static esp_err_t write_pcm(const void *data, size_t bytes, void *ctx)
{
    (void)ctx;
    const uint8_t *p = data;
    TickType_t stall = 0;
    while (bytes > 0) {
        if (atomic_load(&s_abort) || s_track == NULL) {
            return ESP_OK;
        }
        size_t chunk = bytes > WRITE_CHUNK_BYTES ? WRITE_CHUNK_BYTES : bytes;
        size_t w = audio_mixer_track_write(s_track, p, chunk);
        if (w == 0) {
            if (stall == 0) {
                stall = xTaskGetTickCount();
            } else if ((xTaskGetTickCount() - stall) >= pdMS_TO_TICKS(WRITE_STALL_MS * 4)) {
                return ESP_FAIL;
            }
            vTaskDelay(1);
            continue;
        }
        stall = 0;
        p += w;
        bytes -= w;
    }
    return ESP_OK;
}

static void on_player_event(const audio_playback_status_t *status, void *ctx)
{
    (void)ctx;
    if (status == NULL || s_player_cb == NULL) {
        return;
    }
    switch (status->state) {
    case AUDIO_PLAYER_PLAYING:
        s_player_cb(MA_VPLAY_STARTED);
        break;
    case AUDIO_PLAYER_FINISHED:
        s_player_cb(MA_VPLAY_FINISHED);
        break;
    case AUDIO_PLAYER_ERROR:
        s_player_cb(MA_VPLAY_FAILED);
        break;
    default:
        break;
    }
}

esp_err_t ma_voice_audio_start(void (*player_cb)(ma_vplay_evt_t evt))
{
    if (s_track != NULL) {
        return ESP_ERR_INVALID_STATE;
    }
    s_player_cb = player_cb;
    audio_mixer_handle_t mixer = NULL;
    esp_err_t err = audio_hub_get_mixer(&mixer);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "mixer: %s", esp_err_to_name(err));
        return err;
    }
    err = audio_mixer_open_track(mixer, AUDIO_MIXER_TRACK_SYSTEM, "ma_voice", &s_track);
    if (err != ESP_OK) {
        s_track = NULL;
        ESP_LOGE(TAG, "track: %s", esp_err_to_name(err));
        return err;
    }
    uint8_t bits = 0;
    err = audio_mixer_track_info(s_track, &s_rate, &s_channels, &bits);
    if (err != ESP_OK || bits != 16 || s_channels == 0 || s_rate == 0) {
        ESP_LOGE(TAG, "track format rate=%lu ch=%u bits=%u", (unsigned long)s_rate, (unsigned)s_channels,
                 (unsigned)bits);
        audio_mixer_close_track(s_track);
        s_track = NULL;
        return err != ESP_OK ? err : ESP_ERR_NOT_SUPPORTED;
    }

    /* One buffer for the longest tone at the track rate and channel count, in PSRAM. */
    size_t frames = ma_tone_samples(MA_TONE_ERROR, s_rate);
    size_t other = ma_tone_samples(MA_TONE_LISTEN, s_rate);
    if (other > frames) {
        frames = other;
    }
    other = ma_tone_samples(MA_TONE_END, s_rate);
    if (other > frames) {
        frames = other;
    }
    s_tone_cap_frames = frames;
    s_tone_buf = heap_caps_malloc(frames * s_channels * sizeof(int16_t), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (s_tone_buf == NULL) {
        s_tone_buf = heap_caps_malloc(frames * s_channels * sizeof(int16_t), MALLOC_CAP_8BIT);
    }
    if (s_tone_buf == NULL) {
        ESP_LOGE(TAG, "tone buffer: no memory");
        audio_mixer_close_track(s_track);
        s_track = NULL;
        return ESP_ERR_NO_MEM;
    }

    const audio_playback_config_t cfg = {
        .output_format = {.sample_rate = s_rate, .channels = s_channels, .bits = bits},
        .write = write_pcm,
        .write_ctx = NULL,
        .event = on_player_event,
        .event_ctx = NULL,
    };
    ma_mem_mark("player.create.pre");
    err = audio_playback_create(&cfg, &s_player);
    ma_mem_mark("player.create");
    if (err != ESP_OK) {
        s_player = NULL;
        ESP_LOGE(TAG, "player: %s", esp_err_to_name(err));
        return err;
    }
    ESP_LOGI(TAG, "audio ready: track %lu Hz, %u ch", (unsigned long)s_rate, (unsigned)s_channels);
    return ESP_OK;
}

int32_t ma_voice_audio_play_tone(ma_tone_id_t id)
{
    if (s_track == NULL || s_tone_buf == NULL) {
        return -1;
    }
    audio_mixer_track_flush(s_track);  /* a tone that is still playing is replaced, not stacked */
    size_t n = ma_tone_render(s_tone_buf, s_tone_cap_frames, id, s_rate);
    if (n == 0) {
        return -1;
    }
    if (s_channels > 1) {
        /* mono to interleaved, in place from the end */
        for (size_t i = n; i-- > 0;) {
            const int16_t v = s_tone_buf[i];
            for (uint8_t c = 0; c < s_channels; c++) {
                s_tone_buf[i * s_channels + c] = v;
            }
        }
    }
    if (!track_write_all((const uint8_t *)s_tone_buf, n * s_channels * sizeof(int16_t))) {
        ESP_LOGW(TAG, "tone write stalled");
        return -1;
    }
    return (int32_t)((uint64_t)n * 1000u / s_rate);
}

bool ma_voice_audio_track_drained(void)
{
    audio_mixer_track_status_t st;
    if (s_track == NULL || audio_mixer_track_get_status(s_track, &st) != ESP_OK) {
        return true;
    }
    return st.queued_bytes == 0;
}

void ma_voice_audio_flush(void)
{
    if (s_track != NULL) {
        audio_mixer_track_flush(s_track);
    }
}

esp_err_t ma_voice_audio_play_url(const char *url)
{
    if (s_player == NULL) {
        return ESP_ERR_INVALID_STATE;
    }
    atomic_store(&s_abort, false);
    return audio_playback_play(s_player, url, 0, false);
}

void ma_voice_audio_stop_player(void)
{
    atomic_store(&s_abort, true);
    if (s_player != NULL) {
        (void)audio_playback_stop(s_player);
    }
    ma_voice_audio_flush();
}

esp_err_t ma_voice_capture_open(void)
{
    if (s_sub != NULL) {
        return ESP_ERR_INVALID_STATE;
    }
    audio_capture_handle_t cap = NULL;
    esp_err_t err = audio_hub_get_capture(&cap);
    if (err != ESP_OK) {
        return err;
    }
    const audio_capture_sub_format_t fmt = {.sample_rate = MA_VOICE_RATE, .channels = 1, .bits = 16};
    err = audio_capture_open_subscriber(cap, AUDIO_CAPTURE_SUB_SYSTEM, &fmt, "ma_voice", &s_sub);
    if (err != ESP_OK) {
        s_sub = NULL;
        return err;
    }
    s_cap_have = 0;
    return ESP_OK;
}

void ma_voice_capture_close(void)
{
    if (s_sub != NULL) {
        audio_capture_close_subscriber(s_sub);
        s_sub = NULL;
    }
    s_cap_have = 0;
    memset(s_cap_buf, 0, sizeof s_cap_buf);  /* no audio is kept after a turn */
}

const int16_t *ma_voice_capture_read_frame(void)
{
    if (s_sub == NULL) {
        return NULL;
    }
    size_t got = audio_capture_sub_read(s_sub, (uint8_t *)s_cap_buf + s_cap_have,
                                        MA_VOICE_FRAME_BYTES - s_cap_have, 0);
    s_cap_have += got;
    if (s_cap_have < MA_VOICE_FRAME_BYTES) {
        return NULL;
    }
    s_cap_have = 0;
    return s_cap_buf;
}
