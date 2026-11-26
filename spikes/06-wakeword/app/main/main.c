// SPDX-License-Identifier: Apache-2.0
/*
 * Spike S6 (plan 01-15, FND-04, D-01, D-02): the wake-word bench app.
 *
 * Run 3 builds the single-model variant (-DWAKE_VARIANT=hiesp) with a startup stage log, a 2 s heartbeat
 * and a task watchdog that panics, to locate the hang of run 2. Otherwise two ESP-SR WakeNet models
 * (wn10_mosaico, wn10_hiesp) are loaded from ONE packed file,
 * /system/srmodels.bin on the `system` LittleFS partition (srmodel_host_init reads it into PSRAM),
 * not from a `model` partition (the retained layout has none), and run side by side in one AFE (M channel, AEC off, VAD on, NS off, LOW_COST,
 * WakeNet mode 95). A build flag (-DWAKE_VARIANT=mosaico|hiesp) runs one model only.
 *
 * What it prints (the formats the scorer in scripts/score.py reads; nothing about audio):
 *   WAKE t_ms=<ms since boot> model=<name> idx=<1-based model index> frame_ms=<chunk ms>
 *       one line per wake event;
 *   SPIKE_CPU window_ms=<ms> detect_us_avg=<us> frames=<n>
 *       every 10 s: the average time one frame spent in fetch (see the note at fetch_task);
 *   WAKE_LOAD ...   what the path loader found and how long it took (the answer to A4);
 *   WAKE_RTS ...    per-task run-time counters, every 60 s;
 *   MAMEM marks     wake.start (spike_base), wake.models, wake.afe, wake.t60.
 *
 * Privacy (T-01-49): samples exist only in the buffer that is handed to the AFE. They are never
 * logged, stored, sent or written to flash. The system partition is mounted read-only.
 */
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>

#include "bsp/audio.h"
#include "esp_afe_config.h"
#include "esp_afe_sr_iface.h"
#include "esp_afe_sr_models.h"
#include "esp_check.h"
#include "esp_codec_dev.h"
#include "esp_heap_caps.h"
#include "esp_littlefs.h"
#include "esp_log.h"
#include "esp_task_wdt.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "model_path.h"
#include "sdkconfig.h"
#include "spike_base.h"

#define WAKE_MODEL_FILE "/system/srmodels.bin"
#define WAKE_SYSTEM_BASE "/system"
#define WAKE_SYSTEM_LABEL "system"
#define WAKE_SAMPLE_RATE 16000
#define WAKE_CPU_WINDOW_US (10 * 1000 * 1000)
#define WAKE_HEARTBEAT_MS 30000
#define WAKE_RTS_PERIOD_MS 60000
#define WAKE_MAX_MODELS 2
#define WAKE_MAX_READ_ERRORS 5
#define WAKE_STARTUP_BEAT_MS 2000   /* the startup heartbeat period (run 3: locate a hang) */
#define WAKE_STARTUP_BEAT_END_MS 90000

static const char *TAG = "wake";

typedef enum { SRC_MIC = 0, SRC_SYNTHETIC = 1 } wake_source_t;

typedef struct {
    const esp_afe_sr_iface_t *afe;
    esp_afe_sr_data_t *data;
    esp_codec_dev_handle_t mic;
    const char *names[WAKE_MAX_MODELS]; /* index 0 is WakeNet model 1 of the AFE, index 1 model 2 */
    int n_models;
    int feed_samples;     /* per channel, one AFE frame */
    int frame_ms_x10;     /* frame length in tenths of a millisecond */
    volatile wake_source_t source;
    volatile int64_t feed_done_us;
} wake_ctx_t;

static wake_ctx_t s_ctx;

/* Where startup is right now; the heartbeat task prints it, so the last WAKE_HB line says where it stopped. */
static const char *volatile s_stage = "boot";

static void wake_stage(const char *stage)
{
    s_stage = stage;
    ESP_LOGI(TAG, "WAKE_STAGE %s up_ms=%" PRId64, stage, esp_timer_get_time() / 1000);
}

/* Low priority (above idle only), started first: it keeps printing while startup blocks or spins. */
static void startup_beat_task(void *arg)
{
    (void)arg;
    for (;;) {
        const int64_t up_ms = esp_timer_get_time() / 1000;
        ESP_LOGI(TAG, "WAKE_HB up_ms=%" PRId64 " stage=%s", up_ms, s_stage);
        if (up_ms >= WAKE_STARTUP_BEAT_END_MS) {
            break;
        }
        vTaskDelay(pdMS_TO_TICKS(WAKE_STARTUP_BEAT_MS));
    }
    vTaskDelete(NULL);
}

/* One wake event. The only line that says a model woke; no audio, no scores. */
static void wake_log_event(int64_t t_us, const char *model, int idx, int frame_ms_x10)
{
    ESP_LOGI(TAG, "WAKE t_ms=%" PRId64 " model=%s idx=%d frame_ms=%d.%d", t_us / 1000, model, idx,
             frame_ms_x10 / 10, frame_ms_x10 % 10);
}

/* ---------------------------------------------------------------- the filesystem and the path loader */

static esp_err_t wake_mount_system(void)
{
    const esp_vfs_littlefs_conf_t conf = {
        .base_path = WAKE_SYSTEM_BASE,
        .partition_label = WAKE_SYSTEM_LABEL,
        .format_if_mount_failed = false, /* never format the partition */
        .read_only = true,
    };
    const esp_err_t err = esp_vfs_littlefs_register(&conf);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "WAKE_LOAD system mount_failed err=%s", esp_err_to_name(err));
        return err;
    }
    size_t total = 0, used = 0;
    if (esp_littlefs_info(WAKE_SYSTEM_LABEL, &total, &used) == ESP_OK) {
        ESP_LOGI(TAG, "WAKE_LOAD system mounted total=%u used=%u free=%u", (unsigned)total, (unsigned)used,
                 (unsigned)(total - used));
    } else {
        ESP_LOGI(TAG, "WAKE_LOAD system mounted info_unavailable");
    }
    return ESP_OK;
}

/* The packed file on the filesystem, before the loader runs: what is really there. */
static void wake_list_model_dir(void)
{
    struct stat st;
    if (stat(WAKE_MODEL_FILE, &st) != 0) {
        ESP_LOGW(TAG, "WAKE_LOAD srmodel file_missing path=%s", WAKE_MODEL_FILE);
        return;
    }
    ESP_LOGI(TAG, "WAKE_LOAD srmodel file=%s bytes=%ld", WAKE_MODEL_FILE, (long)st.st_size);
}

static srmodel_list_t *wake_load_models(void)
{
    const int64_t t0 = esp_timer_get_time();
    srmodel_list_t *models = srmodel_host_init(WAKE_MODEL_FILE);
    const int64_t ms = (esp_timer_get_time() - t0) / 1000;
    if (!models || models->num <= 0) {
        ESP_LOGE(TAG, "WAKE_LOAD srmodel init_failed path=%s models=%d init_ms=%" PRId64, WAKE_MODEL_FILE,
                 models ? models->num : -1, ms);
        return NULL;
    }
    ESP_LOGI(TAG, "WAKE_LOAD srmodel init_ok path=%s models=%d init_ms=%" PRId64, WAKE_MODEL_FILE, models->num, ms);
    for (int i = 0; i < models->num; ++i) {
        ESP_LOGI(TAG, "WAKE_LOAD srmodel model=%s info=%s", models->model_name[i],
                 models->model_info && models->model_info[i] ? models->model_info[i] : "-");
    }
    return models;
}

/* ---------------------------------------------------------------- the front end */

static esp_err_t wake_create_afe(srmodel_list_t *models)
{
#if CONFIG_WAKE_SPIKE_VARIANT_MOSAICO
    static const char *const wanted[] = {"wn10_mosaico"};
#elif CONFIG_WAKE_SPIKE_VARIANT_HIESP
    static const char *const wanted[] = {"wn10_hiesp"};
#else
    static const char *const wanted[] = {"wn10_mosaico", "wn10_hiesp"};
#endif
    for (size_t i = 0; i < sizeof wanted / sizeof wanted[0]; ++i) {
        char *name = esp_srmodel_filter(models, wanted[i], NULL);
        if (!name) {
            ESP_LOGE(TAG, "WAKE_LOAD srmodel missing model=%s", wanted[i]);
            return ESP_ERR_NOT_FOUND;
        }
        s_ctx.names[s_ctx.n_models++] = name;
    }

    afe_config_t *cfg = afe_config_init("M", models, AFE_TYPE_SR, AFE_MODE_LOW_COST);
    ESP_RETURN_ON_FALSE(cfg, ESP_FAIL, TAG, "afe_config_init failed");
    cfg->aec_init = false;
    cfg->se_init = false;
    cfg->ns_init = false;
    cfg->agc_init = false;
    cfg->vad_init = true;
    cfg->vad_model_name = NULL; /* the built-in VAD; no VADNet file is staged */
    cfg->wakenet_init = true;
    cfg->wakenet_model_name = (char *)s_ctx.names[0];
    cfg->wakenet_model_name_2 = s_ctx.n_models > 1 ? (char *)s_ctx.names[1] : NULL;
    cfg->wakenet_mode = DET_MODE_95;
    cfg->memory_alloc_mode = AFE_MEMORY_ALLOC_MORE_PSRAM;
    cfg = afe_config_check(cfg);
    ESP_RETURN_ON_FALSE(cfg, ESP_FAIL, TAG, "afe_config_check failed");

    wake_stage("afe_handle_from_config.before");
    s_ctx.afe = esp_afe_handle_from_config(cfg);
    wake_stage("afe_handle_from_config.after");
    ESP_RETURN_ON_FALSE(s_ctx.afe, ESP_FAIL, TAG, "no AFE interface for this config");
    const int64_t t0 = esp_timer_get_time();
    wake_stage("afe_create_from_config.before");
    s_ctx.data = s_ctx.afe->create_from_config(cfg);
    wake_stage("afe_create_from_config.after");
    const int64_t ms = (esp_timer_get_time() - t0) / 1000;
    if (!s_ctx.data) {
        /* Two models in one AFE may not be possible: the plan's fallback is one image per model. */
        ESP_LOGE(TAG, "WAKE_LOAD afe create_failed models=%d create_ms=%" PRId64, s_ctx.n_models, ms);
        return ESP_FAIL;
    }
    s_ctx.feed_samples = s_ctx.afe->get_feed_chunksize(s_ctx.data);
    s_ctx.frame_ms_x10 = s_ctx.feed_samples * 10000 / WAKE_SAMPLE_RATE;
    ESP_LOGI(TAG, "WAKE_LOAD afe created models=%d wn1=%s wn2=%s create_ms=%" PRId64 " chunk=%d channels=%d", s_ctx.n_models,
             s_ctx.names[0], s_ctx.n_models > 1 ? s_ctx.names[1] : "-", ms, s_ctx.feed_samples,
             s_ctx.afe->get_feed_channel_num(s_ctx.data));
    s_ctx.afe->print_pipeline(s_ctx.data);
    return ESP_OK;
}

/* ---------------------------------------------------------------- the microphone */

static void wake_open_mic(void)
{
    s_ctx.source = SRC_SYNTHETIC;
#if CONFIG_WAKE_SPIKE_SYNTHETIC_ONLY
    ESP_LOGW(TAG, "WAKE_LOAD source=synthetic reason=configured");
    return;
#else
    esp_codec_dev_handle_t mic = bsp_audio_codec_microphone_init();
    if (!mic) {
        ESP_LOGE(TAG, "WAKE_LOAD mic init_failed");
        ESP_LOGW(TAG, "WAKE_LOAD source=synthetic reason=mic_init");
        return;
    }
    esp_codec_dev_sample_info_t fs = {
        .sample_rate = WAKE_SAMPLE_RATE,
        .channel = 1,
        .bits_per_sample = 16,
    };
    const int open_err = esp_codec_dev_open(mic, &fs);
    if (open_err != ESP_CODEC_DEV_OK) {
        ESP_LOGE(TAG, "WAKE_LOAD mic open_failed err=%d", open_err);
        ESP_LOGW(TAG, "WAKE_LOAD source=synthetic reason=mic_open");
        return;
    }
#if CONFIG_WAKE_SPIKE_INPUT_GAIN_DB > 0
    /* After open: esp_codec_dev_open() restores its cached default input settings. */
    const int gain_err = esp_codec_dev_set_in_gain(mic, (float)CONFIG_WAKE_SPIKE_INPUT_GAIN_DB);
    if (gain_err != ESP_CODEC_DEV_OK) {
        ESP_LOGW(TAG, "WAKE_LOAD mic set_gain_failed err=%d", gain_err);
    }
#endif
    s_ctx.mic = mic;
    s_ctx.source = SRC_MIC;
    ESP_LOGI(TAG, "WAKE_LOAD source=mic rate=%d gain_db=%d", WAKE_SAMPLE_RATE, CONFIG_WAKE_SPIKE_INPUT_GAIN_DB);
#endif
}

/* ---------------------------------------------------------------- the two tasks */

static void feed_task(void *arg)
{
    (void)arg;
    const size_t bytes = (size_t)s_ctx.feed_samples * sizeof(int16_t); /* one channel */
    int16_t *buf = heap_caps_malloc(bytes, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    if (!buf) {
        ESP_LOGE(TAG, "WAKE_LOAD feed no_memory");
        vTaskDelete(NULL);
    }
    uint32_t lcg = 12345;
    int errors = 0;
    TickType_t last = xTaskGetTickCount();
    for (;;) {
        if (s_ctx.source == SRC_MIC) {
            const int err = esp_codec_dev_read(s_ctx.mic, buf, (int)bytes);
            if (err != ESP_CODEC_DEV_OK) {
                if (++errors >= WAKE_MAX_READ_ERRORS) {
                    ESP_LOGE(TAG, "WAKE_LOAD mic read_failed err=%d", err);
                    ESP_LOGW(TAG, "WAKE_LOAD source=synthetic reason=mic_read");
                    s_ctx.source = SRC_SYNTHETIC;
                }
                vTaskDelay(pdMS_TO_TICKS(10));
                continue;
            }
            errors = 0;
        } else {
            /* Low-level pseudo-random samples at the real frame rate: plumbing only. */
            for (int i = 0; i < s_ctx.feed_samples; ++i) {
                lcg = lcg * 1664525u + 1013904223u;
                buf[i] = (int16_t)((int)((lcg >> 16) & 0x7f) - 64);
            }
            vTaskDelayUntil(&last, pdMS_TO_TICKS(s_ctx.frame_ms_x10 / 10));
        }
        s_ctx.afe->feed(s_ctx.data, buf);
        s_ctx.feed_done_us = esp_timer_get_time();
    }
}

/*
 * fetch_task: the AFE runs VAD and WakeNet inside fetch(), which blocks until a frame is fed.
 * The detect time of one frame is therefore the time from the moment the feed of that frame
 * returned (or from the call, when the frame was already there) to the moment fetch returned.
 * It includes scheduling latency, so it is an upper bound of the pure model time; the run-time
 * counters (WAKE_RTS) are the independent figure. Percent of one core = detect_us / 32000.
 */
static void fetch_task(void *arg)
{
    (void)arg;
    int64_t window_start = esp_timer_get_time();
    int64_t sum_us = 0;
    uint32_t frames = 0;
    for (;;) {
        const int64_t t0 = esp_timer_get_time();
        afe_fetch_result_t *res = s_ctx.afe->fetch_with_delay(s_ctx.data, pdMS_TO_TICKS(2000));
        const int64_t t1 = esp_timer_get_time();
        if (res && res->ret_value != ESP_FAIL) {
            const int64_t fed = s_ctx.feed_done_us;
            const int64_t start = (fed > t0 && fed <= t1) ? fed : t0;
            sum_us += t1 - start;
            ++frames;
            if (res->wakeup_state == WAKENET_DETECTED) {
                const int idx = res->wakenet_model_index;
                const char *name = (idx >= 1 && idx <= s_ctx.n_models) ? s_ctx.names[idx - 1] : "unknown";
                wake_log_event(t1, name, idx, s_ctx.frame_ms_x10);
            }
        }
        if (t1 - window_start >= WAKE_CPU_WINDOW_US) {
            if (frames > 0) {
                const int64_t tenths = sum_us * 10 / frames;
                ESP_LOGI(TAG, "SPIKE_CPU window_ms=%" PRId64 " detect_us_avg=%" PRId64 ".%d frames=%" PRIu32,
                         (t1 - window_start) / 1000, tenths / 10, (int)(tenths % 10), frames);
            }
            window_start = t1;
            sum_us = 0;
            frames = 0;
        }
    }
}

/* ---------------------------------------------------------------- run-time counters */

static void wake_log_runtime_stats(void)
{
#if configUSE_TRACE_FACILITY && configGENERATE_RUN_TIME_STATS
    const UBaseType_t cap = uxTaskGetNumberOfTasks() + 4;
    TaskStatus_t *tasks = heap_caps_malloc(cap * sizeof(TaskStatus_t), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (!tasks) {
        return;
    }
    uint32_t total = 0;
    const UBaseType_t n = uxTaskGetSystemState(tasks, cap, &total);
    for (UBaseType_t i = 0; i < n; ++i) {
        ESP_LOGI(TAG, "WAKE_RTS task=%s run=%" PRIu32 " total=%" PRIu32, tasks[i].pcTaskName,
                 (uint32_t)tasks[i].ulRunTimeCounter, total);
    }
    heap_caps_free(tasks);
#else
    ESP_LOGW(TAG, "WAKE_RTS unavailable");
#endif
}

/* ---------------------------------------------------------------- entry */

esp_err_t wake_spike_start(void)
{
    /* The beat first, then the main task joins the task watchdog (panic on a miss, see sdkconfig.defaults):
     * a blocked main task would never starve the idle tasks, so only its own subscription can catch it. */
    xTaskCreate(startup_beat_task, "wake_beat", 3072, NULL, 1, NULL);
    (void)esp_task_wdt_add(NULL);
    wake_stage("mount");
    ESP_RETURN_ON_ERROR(wake_mount_system(), TAG, "system partition");
    wake_list_model_dir();
    wake_stage("models");
    srmodel_list_t *models = wake_load_models();
    ESP_RETURN_ON_FALSE(models, ESP_ERR_NOT_FOUND, TAG, "no models by path");
    spike_mark("models");
    wake_stage("afe");
    ESP_RETURN_ON_ERROR(wake_create_afe(models), TAG, "afe");
    wake_stage("mic");
    wake_open_mic();

    ESP_RETURN_ON_FALSE(xTaskCreate(feed_task, "wake_feed", 4096, NULL, 5, NULL) == pdPASS, ESP_ERR_NO_MEM, TAG,
                        "feed task");
    ESP_RETURN_ON_FALSE(xTaskCreate(fetch_task, "wake_fetch", 6144, NULL, 5, NULL) == pdPASS, ESP_ERR_NO_MEM, TAG,
                        "fetch task");
    spike_mark("afe");
    wake_stage("running");
    return ESP_OK;
}

void app_main(void)
{
    spike_base_start("wake");
    spike_log_step("ready", "wake-word spike, models by path");
    const esp_err_t err = wake_spike_start();
    (void)esp_task_wdt_delete(NULL); /* startup is over, success or not: the watchdog must not fire in the idle loop */
    spike_log_step("start", "err=%d", (int)err);

    int64_t last_rts_ms = 0;
    bool marked_60 = false;
    for (uint32_t beat = 1;; ++beat) {
        vTaskDelay(pdMS_TO_TICKS(WAKE_HEARTBEAT_MS));
        const int64_t up_ms = esp_timer_get_time() / 1000;
        spike_log_step("heartbeat", "n=%" PRIu32 " up_ms=%" PRId64, beat, up_ms);
        if (!marked_60 && up_ms >= 60000) {
            spike_mark("t60");
            marked_60 = true;
        }
        if (up_ms - last_rts_ms >= WAKE_RTS_PERIOD_MS) {
            wake_log_runtime_stats();
            last_rts_ms = up_ms;
        }
    }
}
