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
#include "esp_ae_rate_cvt.h"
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

    /* One buffer for the longest tone at the track rate and channel count, in PSRAM. The longest is
     * MA_TONE_TIMER (8,320 samples at 16 kHz), so size from the maximum of all four (plan 04-14). */
    size_t frames = 0;
    for (int t = MA_TONE_LISTEN; t <= MA_TONE_TIMER; t++) {
        const size_t n = ma_tone_samples((ma_tone_id_t)t, s_rate);
        if (n > frames) {
            frames = n;
        }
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

/* ---- announcement feeder (plan 04-14, HA-05) ----
 *
 * One persistent task (PSRAM stack) reads the announcement from the Wyoming pool through the
 * registered source, converts it from the rate HA sent to the track rate and channel count, and
 * writes it to the one mixer track. It never touches a core: it reports done (the track drained) or
 * failed (a read error, a converter error or a stalled track) through the registered callback and
 * stays silent after an abort. */

#define FEED_IN_SAMPLES   1024
#define FEED_OUT_MAX      4096                 /* mono samples out of one 1,024-sample block */
#define FEED_STACK        6144
#define FEED_DRAIN_MAX_MS 6000

static size_t (*s_src_read)(uint32_t id, int16_t *out, size_t samples);
static void (*s_src_done)(uint32_t id, bool ok);
static TaskHandle_t s_feeder;
static int16_t *s_feed_in;
static int16_t *s_feed_out;
static atomic_bool s_src_abort;
static atomic_bool s_src_busy;
static uint32_t s_src_id;
static uint32_t s_src_rate;
static uint32_t s_src_samples;

void ma_voice_audio_source_init(size_t (*read)(uint32_t id, int16_t *out, size_t samples),
                                void (*done)(uint32_t id, bool ok))
{
    s_src_read = read;
    s_src_done = done;
}

/* Queue bytes to the track, giving up on abort or on a stall. */
static bool feed_write(const uint8_t *p, size_t bytes)
{
    TickType_t stall = 0;
    while (bytes > 0) {
        if (atomic_load(&s_src_abort)) {
            return true;  /* aborted: not a failure */
        }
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

/* Returns true when every sample of the announcement was fed and the track drained. */
static bool feed_one(uint32_t id, uint32_t rate, uint32_t samples)
{
    esp_ae_rate_cvt_handle_t cvt = NULL;
    if (rate == 0 || s_src_read == NULL) {
        return false;
    }
    if (rate != s_rate) {
        esp_ae_rate_cvt_cfg_t cfg = {
            .src_rate = rate,
            .dest_rate = s_rate,
            .channel = 1,
            .bits_per_sample = 16,
            .complexity = 2,
            .perf_type = ESP_AE_RATE_CVT_PERF_TYPE_SPEED,
        };
        if (esp_ae_rate_cvt_open(&cfg, &cvt) != ESP_AE_ERR_OK || cvt == NULL) {
            ESP_LOGW(TAG, "announce: converter open failed (rate %lu)", (unsigned long)rate);
            return false;
        }
        uint32_t need = 0;
        if (esp_ae_rate_cvt_get_max_out_sample_num(cvt, FEED_IN_SAMPLES, &need) != ESP_AE_ERR_OK || need > FEED_OUT_MAX) {
            esp_ae_rate_cvt_close(cvt);
            return false;
        }
    }
    uint32_t got_total = 0;
    bool ok = true;
    while (!atomic_load(&s_src_abort)) {
        const size_t n = s_src_read(id, s_feed_in, FEED_IN_SAMPLES);
        if (n == 0) {
            break;
        }
        got_total += (uint32_t)n;
        size_t out_n = n;
        int16_t *out = s_feed_in;
        if (cvt != NULL) {
            uint32_t produced = FEED_OUT_MAX;
            if (esp_ae_rate_cvt_process(cvt, s_feed_in, (uint32_t)n, s_feed_out, &produced) != ESP_AE_ERR_OK) {
                ok = false;
                break;
            }
            out_n = produced;
            out = s_feed_out;
        } else {
            memcpy(s_feed_out, s_feed_in, n * sizeof(int16_t));
            out = s_feed_out;
        }
        if (s_channels > 1) {
            for (size_t i = out_n; i-- > 0;) {  /* mono to interleaved, in place from the end */
                const int16_t v = out[i];
                for (uint8_t c = 0; c < s_channels; c++) {
                    out[i * s_channels + c] = v;
                }
            }
        }
        if (out_n > 0 && !feed_write((const uint8_t *)out, out_n * s_channels * sizeof(int16_t))) {
            ESP_LOGW(TAG, "announce: track stalled");
            ok = false;
            break;
        }
    }
    if (cvt != NULL) {
        esp_ae_rate_cvt_close(cvt);
    }
    if (atomic_load(&s_src_abort)) {
        return false;
    }
    if (ok && got_total < samples) {
        ESP_LOGW(TAG, "announce: pool read ended early (%lu of %lu)", (unsigned long)got_total, (unsigned long)samples);
        ok = false;  /* a pool read error is not a played announcement */
    }
    /* The samples are in the track; done only once it has played them. */
    const TickType_t start = xTaskGetTickCount();
    while (ok && !atomic_load(&s_src_abort) && !ma_voice_audio_track_drained()) {
        if ((xTaskGetTickCount() - start) >= pdMS_TO_TICKS(FEED_DRAIN_MAX_MS)) {
            ok = false;
            break;
        }
        vTaskDelay(pdMS_TO_TICKS(10));
    }
    return ok;
}

static void feeder_task(void *arg)
{
    (void)arg;
    for (;;) {
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
        const uint32_t id = s_src_id;
        const bool ok = feed_one(id, s_src_rate, s_src_samples);
        const bool aborted = atomic_load(&s_src_abort);
        atomic_store(&s_src_busy, false);
        if (!aborted && s_src_done != NULL) {
            s_src_done(id, ok);
        }
    }
}

static bool feeder_create(void)
{
    if (s_feeder != NULL) {
        return true;
    }
    s_feed_in = heap_caps_malloc(FEED_IN_SAMPLES * sizeof(int16_t), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    s_feed_out = heap_caps_malloc((size_t)FEED_OUT_MAX * s_channels * sizeof(int16_t), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (s_feed_in == NULL || s_feed_out == NULL) {
        free(s_feed_in);
        free(s_feed_out);
        s_feed_in = s_feed_out = NULL;
        return false;
    }
    BaseType_t ok = pdFAIL;
#if CONFIG_FREERTOS_TASK_CREATE_ALLOW_EXT_MEM
    ok = xTaskCreatePinnedToCoreWithCaps(feeder_task, "ma_ann", FEED_STACK, NULL, 4, &s_feeder, tskNO_AFFINITY,
                                         MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
#endif
    if (ok != pdPASS) {
        ok = xTaskCreate(feeder_task, "ma_ann", FEED_STACK, NULL, 4, &s_feeder);
    }
    if (ok != pdPASS) {
        s_feeder = NULL;
        return false;
    }
    return true;
}

esp_err_t ma_voice_audio_play_source(uint32_t id, uint32_t rate, uint32_t samples)
{
    if (s_track == NULL || s_src_read == NULL) {
        return ESP_ERR_INVALID_STATE;
    }
    if (atomic_load(&s_src_busy)) {
        return ESP_ERR_INVALID_STATE;
    }
    if (!feeder_create()) {
        return ESP_ERR_NO_MEM;
    }
    audio_mixer_track_flush(s_track);
    s_src_id = id;
    s_src_rate = rate;
    s_src_samples = samples;
    atomic_store(&s_src_abort, false);
    atomic_store(&s_src_busy, true);
    xTaskNotifyGive(s_feeder);
    return ESP_OK;
}

void ma_voice_audio_stop_source(void)
{
    atomic_store(&s_src_abort, true);
    for (int i = 0; i < 20 && atomic_load(&s_src_busy); i++) {
        vTaskDelay(pdMS_TO_TICKS(5));  /* the feeder leaves its write within a tick or two */
    }
    ma_voice_audio_flush();
}
