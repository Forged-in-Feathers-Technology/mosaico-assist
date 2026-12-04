/*
 * Presence glue (plan 04-19): camera stream, face detection, the pure core and its callbacks.
 *
 * One task owns everything below. The camera frame never leaves it: a detection pass is reduced to ONE boolean
 * before ma_presence_core_sample(); no box, score or pixel is stored, logged or passed on. The only frame-derived
 * numbers that leave the task are counters and timing in the device log (MAPRES face-hit counts, MADET); the
 * per-minute luma summary (MALUMA) exists only in bench builds with CONFIG_MA_PRESENCE_BENCH_LUMA (default off,
 * security audit T-04-51). This file
 * reads no Home Assistant config (main.c passes ma_presence_settings_t) and uses no network API.
 */
#include "sdkconfig.h"

#if CONFIG_MA_PRESENCE_ENABLE

#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include <new>

#include "esp_check.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "esp_heap_caps.h"
#include "esp_cache.h"
#include "nvs.h"
#include "driver/ppa.h"

#include "ma_memprobe.h"
#include "ma_presence.h"
#include "mosaico_camera_service.h"

#include "human_face_detect.hpp"

static const char *TAG = "ma_pres";

/* The on-device consent grant (D-19): u8 under key `granted`, 1 = on, 2 = ha, absent = none. Written only from
 * save_grant(), which only a CONSENT_SAVE action reaches, and a non-off CONSENT_SAVE exists only after an Allow. */
#define CONSENT_NS "ma_pres"
#define CONSENT_KEY "granted"

#define TASK_STACK 12288
#define TASK_PRIO 3
#define QUEUE_LEN 8
#define LOG_EVERY_MS 60000u
#define FRAME_FAIL_LIMIT 5

#if CONFIG_MA_PRESENCE_PAUSE_DEFAULT_HOLD
#define PAUSE_DEFAULT MA_PRES_PAUSE_HOLD
#else
#define PAUSE_DEFAULT MA_PRES_PAUSE_STOP
#endif

typedef enum { MSG_SETTINGS = 1, MSG_TURN, MSG_REMOTE, MSG_CONSENT_ANSWER, MSG_CONSENT_SHOWN } msg_kind_t;

typedef struct {
    msg_kind_t kind;
    ma_presence_settings_t settings;
    bool flag;
} msg_t;

static ma_presence_core_t s_core;
static ma_presence_cbs_t s_cbs;
static QueueHandle_t s_q;
static bool s_started;
static const char *volatile s_state_name = "off";

/* Presence task state (touched by the task only). */
static mosaico_camera_handle_t s_cam;
static bool s_streaming;     /* the stream really runs: the dot follows this */
static bool s_stop_pending;  /* a stop_stream failed: retry on the next wake */
static bool s_paused;        /* a voice turn is active */
/* Newest turn and remote state from the callers, written before the queue post: a dropped post (timeout 0)
 * or a remote change before start is applied by reconcile() (review WR-02). -1 none. */
static volatile int8_t s_turn_latest = -1;
static volatile int8_t s_remote_latest = -1;
static int8_t s_remote_applied = -1;
static bool s_cam_err;       /* a start failed or the frames are unusable: no retry loop */
static int s_cam_rep = -1;   /* last camera availability told to the core: -1 none, else ma_pres_cam_t */
static uint32_t s_next_sample_ms;
static uint32_t s_frame_fail;
static bool s_first_stream_marked;
static bool s_fmt_logged;
static HumanFaceDetect *s_det;
static bool s_det_loaded;    /* the lazy model load happened in the first run() */

/* The camera module sits sideways on the Mosaico, and the face model does not find a face lying on its side.
 * Like the BSP ai_model_gallery example, each frame goes through the PPA: UYVY to RGB888 (BGR byte order for
 * esp-dl), rotated 90 degrees, at half size (the detector shrinks to 160 x 120 anyway). The buffer is task-local
 * and lives as long as the detector. */
#define CONV_SCALE 0.5f
static ppa_client_handle_t s_ppa;
static uint8_t *s_conv;
static size_t s_conv_size;
/* The camera sits a quarter turn from the screen (the vendor preview rotates 90 too; the 04-20 MAORI test
 * found faces only at 90). The face model takes 160 x 120 and stretches without keeping the aspect, so the
 * pass crops a 4:3 landscape block of the rotated picture: block_h becomes the output width, block_w the
 * output height. A portrait input squashed every face to about 70 % of its height. */
#define CROP_NUM 3u
#define CROP_DEN 4u

#if CONFIG_MA_PRESENCE_BENCH_LUMA
/* MALUMA (bench only, default off; security audit T-04-51): per-window face hits and the min/avg/max of the
 * per-frame mean luma. Numbers only; no pixels leave the task. */
#define LUMA_STEP 16u
static uint32_t s_win_faces;
static uint32_t s_luma_n;
static uint64_t s_luma_sum;
static uint8_t s_luma_min = 255, s_luma_max;
#endif

/* MADET: the whole detection call, preprocess included. Durations and a count only. */
static uint32_t s_det_n;
static uint64_t s_det_sum_us;
static uint32_t s_det_max_us;
static uint32_t s_log_ms;

static uint32_t now_ms(void)
{
    return (uint32_t)(esp_timer_get_time() / 1000);
}

static void refresh_state(void)
{
    s_state_name = ma_presence_core_state_name(&s_core);
}

/* ---------------------------------------------------------------------------------------- consent */

static ma_pres_mode_t load_grant(void)
{
    nvs_handle_t h;
    if (nvs_open(CONSENT_NS, NVS_READONLY, &h) != ESP_OK) {
        return MA_PRES_MODE_OFF;
    }
    uint8_t v = 0;
    const esp_err_t err = nvs_get_u8(h, CONSENT_KEY, &v);
    nvs_close(h);
    if (err != ESP_OK) {
        return MA_PRES_MODE_OFF;
    }
    return v == 1 ? MA_PRES_MODE_ON : v == 2 ? MA_PRES_MODE_HA : MA_PRES_MODE_OFF;
}

/* A flash write must not run on a task whose stack is in PSRAM (cache_utils.c asserts a sane stack while the
 * cache is off), and the presence task's stack is. The write runs on a short-lived internal-stack task and the
 * presence task waits for it. */
typedef struct {
    ma_pres_mode_t mode;
    esp_err_t err;
    TaskHandle_t waiter;
} save_job_t;
static save_job_t s_save_job;
static bool s_save_busy;

static void save_worker(void *arg)
{
    save_job_t *j = (save_job_t *)arg;
    nvs_handle_t h;
    esp_err_t err = nvs_open(CONSENT_NS, NVS_READWRITE, &h);
    if (err == ESP_OK) {
        if (j->mode == MA_PRES_MODE_ON || j->mode == MA_PRES_MODE_HA) {
            err = nvs_set_u8(h, CONSENT_KEY, j->mode == MA_PRES_MODE_ON ? 1 : 2);
        } else {
            err = nvs_erase_key(h, CONSENT_KEY);
            if (err == ESP_ERR_NVS_NOT_FOUND) {
                err = ESP_OK;
            }
        }
        if (err == ESP_OK) {
            err = nvs_commit(h);
        }
        nvs_close(h);
    }
    j->err = err;
    xTaskNotifyGive(j->waiter);
    vTaskDelete(nullptr);
}

/* Store (ON or HA) or forget (OFF) the grant. A failure is logged once with the code only and leaves the
 * in-RAM consent as it is. */
static void save_grant(ma_pres_mode_t mode)
{
    static bool logged;
    esp_err_t err = ESP_ERR_INVALID_STATE;
    if (!s_save_busy) {
        s_save_busy = true;
        s_save_job.mode = mode;
        s_save_job.err = ESP_FAIL;
        s_save_job.waiter = xTaskGetCurrentTaskHandle();
        (void)ulTaskNotifyTake(pdTRUE, 0); /* clear a stale notification */
        if (xTaskCreate(save_worker, "ma_pres_nvs", 4096, &s_save_job, TASK_PRIO, nullptr) == pdPASS) {
            if (ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(5000)) != 0) {
                err = s_save_job.err;
                s_save_busy = false;
            } else {
                err = ESP_ERR_TIMEOUT; /* the worker still owns the job: stay busy, never reuse it */
            }
        } else {
            err = ESP_ERR_NO_MEM;
            s_save_busy = false;
        }
    }
    if (err != ESP_OK && !logged) {
        logged = true;
        ESP_LOGW(TAG, "consent store failed: %d", (int)err);
    }
}

/* ---------------------------------------------------------------------------------------- camera */

static void delete_detector(void)
{
    if (s_ppa != nullptr) {
        (void)ppa_unregister_client(s_ppa);
        s_ppa = nullptr;
    }
    if (s_conv != nullptr) {
        heap_caps_free(s_conv);
        s_conv = nullptr;
        s_conv_size = 0;
    }
    if (s_det != nullptr) {
        delete s_det;
        s_det = nullptr;
        s_det_loaded = false;
        ma_mem_mark("pres.del");
    }
}

static void set_cam_report(ma_pres_cam_t cam)
{
    s_cam_rep = (int)cam;
    ma_presence_core_set_camera(&s_core, cam, now_ms());
}

static void do_stop(void)
{
    if (!s_streaming || s_cam == nullptr) {
        s_stop_pending = false;
        return;
    }
    const esp_err_t err = mosaico_camera_stop_stream(s_cam);
    if (err != ESP_OK) {
        /* The stream is still running: the dot stays on and the stop is retried. */
        s_stop_pending = true;
        ESP_LOGW(TAG, "stop_stream failed: %s", esp_err_to_name(err));
        return;
    }
    (void)mosaico_camera_close(s_cam);
    s_stop_pending = false;
    s_streaming = false;
    ma_presence_core_stream(&s_core, false, now_ms());
    if (s_cbs.on_stream != nullptr) {
        s_cbs.on_stream(false, s_cbs.ctx);
    }
}

static void fail_camera(const char *why)
{
    ESP_LOGW(TAG, "camera unusable: %s", why);
    do_stop();
    s_cam_err = true;
    set_cam_report(MA_PRES_CAM_ERROR);
}

static void do_start(void)
{
    if (s_streaming) {
        return;
    }
    if (!mosaico_camera_service_is_available()) {
        set_cam_report(MA_PRES_CAM_NONE);
        return;
    }
    mosaico_camera_handle_t cam = nullptr;
    esp_err_t err = mosaico_camera_service_get_default(&cam);
    if (err != ESP_OK || cam == nullptr) {
        ESP_LOGW(TAG, "no camera handle: %s", esp_err_to_name(err));
        s_cam_err = true;
        set_cam_report(MA_PRES_CAM_ERROR);
        return;
    }
    err = mosaico_camera_open(cam);
    if (err == ESP_OK) {
        err = mosaico_camera_start_stream(cam);
        if (err != ESP_OK) {
            (void)mosaico_camera_close(cam);
        }
    }
    mosaico_camera_pipeline_stats_t st = {};
    if (err == ESP_OK) {
        err = mosaico_camera_get_pipeline_stats(cam, &st);
        if (err == ESP_OK && !st.streaming) {
            err = ESP_ERR_INVALID_STATE;
        }
        if (err != ESP_OK) {
            /* the stream may be running: never leave it on without the dot (review CR-01) */
            (void)mosaico_camera_stop_stream(cam);
            (void)mosaico_camera_close(cam);
        }
    }
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "camera start failed: %s", esp_err_to_name(err));
        s_cam_err = true;
        set_cam_report(MA_PRES_CAM_ERROR);
        return;
    }
    /* Started and the pipeline reports streaming: only now does the dot light (PRES-03). */
    s_cam = cam;
    s_streaming = true;
    s_frame_fail = 0;
    s_next_sample_ms = now_ms();
    if (!s_first_stream_marked) {
        s_first_stream_marked = true;
        ma_mem_mark("pres.stream");
    }
    ma_presence_core_stream(&s_core, true, now_ms());
    if (s_cbs.on_stream != nullptr) {
        s_cbs.on_stream(true, s_cbs.ctx);
    }
}

static void do_discard(void)
{
    if (!s_streaming || s_cam == nullptr) {
        return;
    }
    mosaico_camera_pipeline_stats_t st = {};
    uint32_t n = 2;
    if (mosaico_camera_get_pipeline_stats(s_cam, &st) == ESP_OK && st.buffer_count > 0) {
        n = st.buffer_count;
    }
    (void)mosaico_camera_discard_frames(s_cam, n);
}

/* Tell the core what the camera slot offers. `force` also clears an earlier start error (a mode or remote
 * change is the only retry). */
static void refresh_camera(bool force)
{
    if (force) {
        s_cam_err = false;
    }
    if (s_cam_err) {
        return;
    }
    const ma_pres_cam_t want = mosaico_camera_service_is_available() ? MA_PRES_CAM_OK : MA_PRES_CAM_NONE;
    if (!force && s_cam_rep == (int)want) {
        return;
    }
    set_cam_report(want);
    if (want == MA_PRES_CAM_NONE && s_streaming) {
        do_stop(); /* the module went away: the core emits no stop for it */
    }
}

/* ---------------------------------------------------------------------------------------- detection */

/* One pass: get a frame, convert it upright (see s_conv), return the frame, run the detector on the copy, and
 * reduce the result to a boolean. Every path returns the frame before it returns. */
static void detect_pass(void)
{
    if (s_det == nullptr) {
        ma_mem_mark("pres.pre");
        s_det = new (std::nothrow) HumanFaceDetect();
        if (s_det == nullptr) {
            fail_camera("detector allocation");
            return;
        }
    }
    mosaico_camera_frame_t frame = {};
    esp_err_t err = mosaico_camera_get_frame(s_cam, &frame);
    if (err != ESP_OK) {
        if (++s_frame_fail >= FRAME_FAIL_LIMIT) {
            fail_camera("no frames");
        }
        return;
    }
    s_frame_fail = 0;

    const uint32_t bpl = frame.bytes_per_line != 0 ? frame.bytes_per_line : frame.width * 2u;
    if (frame.pixel_format != V4L2_PIX_FMT_UYVY || bpl < frame.width * 2u || (bpl % 2u) != 0 ||
        frame.width > UINT16_MAX || frame.height > UINT16_MAX) {
        (void)mosaico_camera_return_frame(s_cam, &frame);
        if (!s_fmt_logged) {
            s_fmt_logged = true;
            ESP_LOGW(TAG, "frame format not usable for detection");
        }
        fail_camera("frame format");
        return;
    }
    /* 4:3 landscape after the quarter turn: the source block keeps the full height (the output width) and a
     * centred width of height * 3/4 (the output height), never wider than the frame */
    uint32_t blk_h = frame.height;
    uint32_t blk_w = (blk_h * CROP_NUM / CROP_DEN) & ~1u;
    if (blk_w > frame.width) {
        blk_w = frame.width & ~1u;
        blk_h = blk_w * CROP_DEN / CROP_NUM;
    }
    const uint32_t blk_x = ((frame.width - blk_w) / 2u) & ~1u;
    const uint32_t blk_y = (frame.height - blk_h) / 2u;
    const uint32_t out_w = (uint32_t)(blk_h * CONV_SCALE) & ~1u;
    const uint32_t out_h = (uint32_t)(blk_w * CONV_SCALE) & ~1u;
    const size_t need = (size_t)out_w * out_h * 3u;
    if (s_ppa == nullptr) {
        ppa_client_config_t pc = {};
        pc.oper_type = PPA_OPERATION_SRM;
        pc.max_pending_trans_num = 1;
        if (ppa_register_client(&pc, &s_ppa) != ESP_OK) {
            s_ppa = nullptr;
            (void)mosaico_camera_return_frame(s_cam, &frame);
            fail_camera("ppa client");
            return;
        }
    }
    if (s_conv == nullptr || s_conv_size < need) {
        if (s_conv != nullptr) {
            heap_caps_free(s_conv);
        }
        const size_t align = 128; /* a whole PSRAM cache line on either side, so the msync never cuts a line */
        const size_t sz = (need + align - 1) / align * align;
        s_conv = (uint8_t *)heap_caps_aligned_calloc(align, 1, sz, MALLOC_CAP_SPIRAM);
        s_conv_size = s_conv != nullptr ? sz : 0;
        if (s_conv == nullptr) {
            (void)mosaico_camera_return_frame(s_cam, &frame);
            fail_camera("conversion buffer");
            return;
        }
    }
    (void)esp_cache_msync((void *)frame.data, frame.size, ESP_CACHE_MSYNC_FLAG_DIR_M2C | ESP_CACHE_MSYNC_FLAG_INVALIDATE);
#if CONFIG_MA_PRESENCE_BENCH_LUMA
    {
        /* MALUMA: mean of the Y bytes (UYVY: odd offsets) on a coarse grid of the crop */
        const uint8_t *px = (const uint8_t *)frame.data;
        uint32_t sum = 0, n = 0;
        for (uint32_t y = blk_y; y < blk_y + blk_h; y += LUMA_STEP) {
            const uint8_t *row = px + (size_t)y * bpl;
            for (uint32_t x = blk_x; x < blk_x + blk_w; x += LUMA_STEP) {
                sum += row[x * 2u + 1u];
                n++;
            }
        }
        if (n != 0) {
            const uint8_t m = (uint8_t)(sum / n);
            s_luma_sum += m;
            s_luma_n++;
            s_luma_min = m < s_luma_min ? m : s_luma_min;
            s_luma_max = m > s_luma_max ? m : s_luma_max;
        }
    }
#endif

    const int64_t t0 = esp_timer_get_time();
    ppa_srm_oper_config_t op = {};
    op.in.buffer = frame.data;
    op.in.pic_w = bpl / 2u;
    op.in.pic_h = frame.height;
    op.in.block_w = blk_w;
    op.in.block_h = blk_h;
    op.in.block_offset_x = blk_x;
    op.in.block_offset_y = blk_y;
    op.in.srm_cm = PPA_SRM_COLOR_MODE_YUV422_UYVY;
    op.in.yuv_range = PPA_COLOR_RANGE_LIMIT;
    op.in.yuv_std = PPA_COLOR_CONV_STD_RGB_YUV_BT601;
    op.out.buffer = s_conv;
    op.out.buffer_size = s_conv_size;
    op.out.pic_w = out_w;
    op.out.pic_h = out_h;
    op.out.srm_cm = PPA_SRM_COLOR_MODE_RGB888;
    op.rotation_angle = PPA_SRM_ROTATION_ANGLE_90;
    op.scale_x = CONV_SCALE;
    op.scale_y = CONV_SCALE;
    op.mode = PPA_TRANS_MODE_BLOCKING;
    err = ppa_do_scale_rotate_mirror(s_ppa, &op);
    (void)mosaico_camera_return_frame(s_cam, &frame); /* the converted copy is all the detector needs */
    if (err != ESP_OK) {
        if (++s_frame_fail >= FRAME_FAIL_LIMIT) {
            fail_camera("ppa convert");
        }
        return;
    }
    (void)esp_cache_msync(s_conv, s_conv_size, ESP_CACHE_MSYNC_FLAG_DIR_M2C | ESP_CACHE_MSYNC_FLAG_INVALIDATE);

    dl::image::img_t img;
    img.data = s_conv;
    img.width = (uint16_t)out_w;
    img.height = (uint16_t)out_h;
    img.pix_type = dl::image::DL_IMAGE_PIX_TYPE_BGR888;

    bool face = false;
    {
        auto &results = s_det->run(img);
        face = !results.empty();
    }
#if CONFIG_MA_PRESENCE_BENCH_LUMA
    if (face) {
        s_win_faces++;
    }
#endif
    const int64_t dt = esp_timer_get_time() - t0;

    if (!s_det_loaded) {
        s_det_loaded = true; /* the lazy model load happened inside the first run() */
        ma_mem_mark("pres.post");
    }
    s_det_n++;
    s_det_sum_us += (uint64_t)dt;
    if ((uint32_t)dt > s_det_max_us) {
        s_det_max_us = (uint32_t)dt;
    }
    ma_presence_core_sample(&s_core, face, now_ms());
}

/* ---------------------------------------------------------------------------------------- actions */

static void drain_actions(void)
{
    ma_pres_act_t acts[MA_PRES_QUEUE_MAX];
    for (;;) {
        const size_t n = ma_presence_core_take_actions(&s_core, acts, MA_PRES_QUEUE_MAX);
        if (n == 0) {
            break;
        }
        for (size_t i = 0; i < n; i++) {
            switch (acts[i].kind) {
            case MA_PRES_ACT_START_STREAM:
                do_start();
                break;
            case MA_PRES_ACT_STOP_STREAM:
                do_stop();
                break;
            case MA_PRES_ACT_DISCARD_FRAMES:
                do_discard();
                break;
            case MA_PRES_ACT_PUBLISH:
                if (s_cbs.on_publish != nullptr) {
                    s_cbs.on_publish(acts[i].occupied, s_cbs.ctx);
                }
                if (!acts[i].occupied && s_cbs.on_clear != nullptr) {
                    s_cbs.on_clear(s_cbs.ctx);
                }
                break;
            case MA_PRES_ACT_WAKE:
                if (s_cbs.on_wake != nullptr) {
                    s_cbs.on_wake(s_cbs.ctx);
                }
                break;
            case MA_PRES_ACT_CONSENT_ASK:
                if (s_cbs.on_consent != nullptr) {
                    s_cbs.on_consent(true, s_cbs.ctx);
                }
                break;
            case MA_PRES_ACT_CONSENT_CLOSE:
                if (s_cbs.on_consent != nullptr) {
                    s_cbs.on_consent(false, s_cbs.ctx);
                }
                break;
            case MA_PRES_ACT_CONSENT_SAVE:
                save_grant((ma_pres_mode_t)acts[i].granted_mode);
                break;
            case MA_PRES_ACT_STATE:
            default:
                break;
            }
        }
    }
    refresh_state();
}

static void apply_settings_in_task(const ma_presence_settings_t *s)
{
    ma_pres_cfg_t cfg = s_core.cfg;
    if (s->clear_s != 0) {
        cfg.clear_ms = s->clear_s * 1000u;
    }
    cfg.pause = s->pause_set ? s->pause : PAUSE_DEFAULT;
    if (cfg.clear_ms != s_core.cfg.clear_ms || cfg.pause != s_core.cfg.pause) {
        ma_presence_core_set_cfg(&s_core, &cfg, now_ms());
    }
    if (s->mode != s_core.mode) {
        if (s->mode != MA_PRES_MODE_OFF) {
            refresh_camera(true);
        }
        ma_presence_core_set_mode(&s_core, s->mode, now_ms());
    }
}

static void handle_msg(const msg_t *m)
{
    switch (m->kind) {
    case MSG_SETTINGS:
        apply_settings_in_task(&m->settings);
        break;
    case MSG_TURN:
        s_paused = m->flag;
        ma_presence_core_turn(&s_core, m->flag, now_ms());
        break;
    case MSG_REMOTE:
        s_remote_applied = m->flag ? 1 : 0;
        if (m->flag) {
            refresh_camera(true);
        }
        ma_presence_core_set_remote(&s_core, m->flag, now_ms());
        break;
    case MSG_CONSENT_ANSWER:
        ma_presence_core_consent(&s_core, m->flag, now_ms());
        break;
    case MSG_CONSENT_SHOWN:
        ma_presence_core_consent_shown(&s_core, m->flag, now_ms());
        break;
    }
}

static void log_periodic(uint32_t now)
{
    if (s_core.mode == MA_PRES_MODE_OFF || (uint32_t)(now - s_log_ms) < LOG_EVERY_MS) {
        return;
    }
    s_log_ms = now;
    char line[160];
    if (ma_presence_format_mapres(&s_core, (uint32_t)(esp_timer_get_time() / 1000000), line, sizeof line) > 0) {
        ESP_LOGI(TAG, "%s", line);
    }
    ESP_LOGI(TAG, "MADET n=%u avg_ms=%u max_ms=%u", (unsigned)s_det_n,
             (unsigned)(s_det_n != 0 ? (s_det_sum_us / s_det_n) / 1000 : 0), (unsigned)(s_det_max_us / 1000));
    s_det_n = 0;
    s_det_sum_us = 0;
    s_det_max_us = 0;
#if CONFIG_MA_PRESENCE_BENCH_LUMA
    ESP_LOGI(TAG, "MALUMA faces=%u luma_min=%u luma_avg=%u luma_max=%u", (unsigned)s_win_faces,
             (unsigned)(s_luma_n != 0 ? s_luma_min : 0), (unsigned)(s_luma_n != 0 ? s_luma_sum / s_luma_n : 0),
             (unsigned)s_luma_max);
    s_win_faces = 0;
    s_luma_n = 0;
    s_luma_sum = 0;
    s_luma_min = 255;
    s_luma_max = 0;
#endif
}

static void reconcile(void)
{
    const int8_t turn = s_turn_latest;
    if (turn >= 0 && (turn == 1) != s_paused) {
        msg_t m = {};
        m.kind = MSG_TURN;
        m.flag = turn == 1;
        handle_msg(&m);
        drain_actions();
    }
    const int8_t remote = s_remote_latest;
    if (remote >= 0 && remote != s_remote_applied) {
        msg_t m = {};
        m.kind = MSG_REMOTE;
        m.flag = remote == 1;
        handle_msg(&m);
        drain_actions();
    }
}

static void presence_task(void *arg)
{
    (void)arg;
    const uint32_t period_ms = 1000u / (uint32_t)CONFIG_MA_PRESENCE_RATE_HZ;
    s_log_ms = now_ms();
    for (;;) {
        TickType_t wait = pdMS_TO_TICKS(1000);
        if (s_streaming && !s_paused && !s_stop_pending) {
            const int32_t until = (int32_t)(s_next_sample_ms - now_ms());
            wait = until <= 0 ? 0 : pdMS_TO_TICKS((uint32_t)until) + 1;
        }
        msg_t m;
        if (xQueueReceive(s_q, &m, wait) == pdTRUE) {
            handle_msg(&m);
            drain_actions();
        }
        reconcile();
        const uint32_t now = now_ms();
        if (s_core.mode != MA_PRES_MODE_OFF) {
            refresh_camera(false);
        }
        if (s_stop_pending) {
            do_stop();
        }
        ma_presence_core_tick(&s_core, now);
        drain_actions();
        if (s_streaming && !s_paused && !s_stop_pending && (int32_t)(now - s_next_sample_ms) >= 0) {
            s_next_sample_ms = now + period_ms;
            detect_pass();
            drain_actions();
        }
        if (!ma_presence_core_wants_camera(&s_core) && !s_streaming) {
            delete_detector(); /* presence turned off: return the model memory */
        }
        log_periodic(now);
    }
}

/* ---------------------------------------------------------------------------------------- API */

extern "C" esp_err_t ma_presence_start(const ma_presence_cbs_t *cbs, const ma_presence_settings_t *settings)
{
    if (s_started) {
        return ESP_ERR_INVALID_STATE;
    }
    s_q = xQueueCreate(QUEUE_LEN, sizeof(msg_t));
    if (s_q == nullptr) {
        return ESP_ERR_NO_MEM;
    }
    if (cbs != nullptr) {
        s_cbs = *cbs;
    }
    ma_pres_cfg_t cfg;
    ma_presence_core_cfg_default(&cfg);
    cfg.pause = PAUSE_DEFAULT;
    ma_presence_core_init(&s_core, &cfg, now_ms()); /* mode OFF: the camera stays closed until the first message */
    /* a stored grant equal to the first mode starts without a prompt; any other asks (D-19) */
    ma_presence_core_restore_consent(&s_core, load_grant());
    refresh_state();

    BaseType_t ok = pdFAIL;
#if CONFIG_FREERTOS_TASK_CREATE_ALLOW_EXT_MEM
    ok = xTaskCreatePinnedToCoreWithCaps(presence_task, "ma_pres", TASK_STACK, nullptr, TASK_PRIO, nullptr,
                                         tskNO_AFFINITY, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
#endif
    if (ok != pdPASS) {
        ok = xTaskCreate(presence_task, "ma_pres", TASK_STACK, nullptr, TASK_PRIO, nullptr);
    }
    if (ok != pdPASS) {
        vQueueDelete(s_q);
        s_q = nullptr;
        return ESP_ERR_NO_MEM;
    }
    s_started = true;
    if (settings != nullptr) {
        ma_presence_apply_settings(settings);
    }
    return ESP_OK;
}

extern "C" void ma_presence_apply_settings(const ma_presence_settings_t *settings)
{
    if (!s_started || settings == nullptr) {
        return;
    }
    msg_t m = {};
    m.kind = MSG_SETTINGS;
    m.settings = *settings;
    if (xQueueSend(s_q, &m, pdMS_TO_TICKS(100)) != pdTRUE) {
        ESP_LOGW(TAG, "settings dropped: queue full");
    }
}

extern "C" void ma_presence_set_turn(bool in_turn)
{
    s_turn_latest = in_turn ? 1 : 0;
    if (!s_started) {
        return;
    }
    msg_t m = {};
    m.kind = MSG_TURN;
    m.flag = in_turn;
    (void)xQueueSend(s_q, &m, 0);
}

extern "C" void ma_presence_set_remote(bool on)
{
    s_remote_latest = on ? 1 : 0;   /* kept before start too: the first reconcile() applies it */
    if (!s_started) {
        return;
    }
    msg_t m = {};
    m.kind = MSG_REMOTE;
    m.flag = on;
    (void)xQueueSend(s_q, &m, 0);
}

extern "C" void ma_presence_consent_answer(bool allow)
{
    if (!s_started) {
        return;
    }
    msg_t m = {};
    m.kind = MSG_CONSENT_ANSWER;
    m.flag = allow;
    if (xQueueSend(s_q, &m, 0) != pdTRUE) {
        ESP_LOGW(TAG, "consent answer dropped: queue full");
    }
}

extern "C" void ma_presence_consent_shown(bool shown)
{
    if (!s_started) {
        return;
    }
    msg_t m = {};
    m.kind = MSG_CONSENT_SHOWN;
    m.flag = shown;
    if (xQueueSend(s_q, &m, 0) != pdTRUE) {
        ESP_LOGW(TAG, "consent shown dropped: queue full");
    }
}

extern "C" const char *ma_presence_state_name(void)
{
    return s_state_name;
}

#endif /* CONFIG_MA_PRESENCE_ENABLE */
