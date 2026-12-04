/*
 * Presence decision core: see ma_presence_core.h. Pure C, fixed state, no allocation, no IDF header.
 * The only camera-derived input is the boolean of ma_presence_core_sample().
 */
#include "ma_presence_core.h"

#include <stdio.h>
#include <string.h>

enum { ST_OFF = 0, ST_WAIT, ST_CLEAR, ST_OCCUPIED, ST_NOCAM, ST_ERROR, ST_ASK, ST_DENIED };

static const char *const k_state_names[] = {"off", "wait", "clear", "occupied", "nocam", "error", "ask", "denied"};

void ma_presence_core_cfg_default(ma_pres_cfg_t *cfg)
{
    cfg->occupy_ms = 1000;
    cfg->miss_ms = 5000;
    cfg->clear_ms = 120000;
    cfg->wake_gap_ms = 10000;
    cfg->pause = MA_PRES_PAUSE_STOP;
}

static void push(ma_presence_core_t *p, ma_pres_act_kind_t kind, bool occupied)
{
    if (p->q_len >= MA_PRES_QUEUE_MAX) {
        return;
    }
    ma_pres_act_t *a = &p->q[(uint8_t)((p->q_head + p->q_len) % MA_PRES_QUEUE_MAX)];
    a->kind = kind;
    a->occupied = occupied;
    a->granted_mode = 0;
    p->q_len++;
}

static void push_save(ma_presence_core_t *p, ma_pres_mode_t granted)
{
    if (p->q_len >= MA_PRES_QUEUE_MAX) {
        return;
    }
    push(p, MA_PRES_ACT_CONSENT_SAVE, false);
    p->q[(uint8_t)((p->q_head + p->q_len - 1) % MA_PRES_QUEUE_MAX)].granted_mode = (uint8_t)granted;
}

bool ma_presence_core_wants_camera(const ma_presence_core_t *p)
{
    if (p->consent != MA_PRES_CONSENT_GRANTED) {
        return false;
    }
    return p->mode == MA_PRES_MODE_ON || (p->mode == MA_PRES_MODE_HA && p->remote);
}

static bool usable(const ma_presence_core_t *p)
{
    return p->cam != MA_PRES_CAM_NONE && p->cam != MA_PRES_CAM_ERROR;
}

static bool streaming(const ma_presence_core_t *p)
{
    return p->requested || p->stream_open;
}

static uint8_t state_of(const ma_presence_core_t *p)
{
    if (p->mode == MA_PRES_MODE_OFF) {
        return ST_OFF;
    }
    if (p->consent == MA_PRES_CONSENT_PENDING) {
        return ST_ASK;
    }
    if (p->consent == MA_PRES_CONSENT_DENIED) {
        return ST_DENIED;
    }
    if (p->mode == MA_PRES_MODE_HA && !p->remote) {
        return ST_WAIT;
    }
    if (p->cam == MA_PRES_CAM_NONE) {
        return ST_NOCAM;
    }
    if (p->cam == MA_PRES_CAM_ERROR) {
        return ST_ERROR;
    }
    return p->occupied ? ST_OCCUPIED : ST_CLEAR;
}

const char *ma_presence_core_state_name(const ma_presence_core_t *p)
{
    return k_state_names[state_of(p)];
}

static void finish(ma_presence_core_t *p)
{
    uint8_t st = state_of(p);
    if (st != p->last_state) {
        p->last_state = st;
        push(p, MA_PRES_ACT_STATE, false);
    }
}

static void reset_run(ma_presence_core_t *p)
{
    p->run_valid = false;
    p->run_confirmed = false;
}

static void publish_clear(ma_presence_core_t *p)
{
    if (p->occupied) {
        p->occupied = false;
        p->k.clear++;
        push(p, MA_PRES_ACT_PUBLISH, false);
    }
}

/* Presence can no longer see: do not claim a presence it cannot observe, and forget the face history. */
static void quiesce(ma_presence_core_t *p)
{
    reset_run(p);
    p->last_face_valid = false;
    publish_clear(p);
}

static void sync_start(ma_presence_core_t *p)
{
    if (ma_presence_core_wants_camera(p) && usable(p) && !(p->paused && p->pause_stop) && !streaming(p)) {
        p->requested = true;
        p->k.stream_starts++;
        push(p, MA_PRES_ACT_START_STREAM, false);
    }
}

static void emit_stop(ma_presence_core_t *p)
{
    if (streaming(p)) {
        p->k.stream_stops++;
        push(p, MA_PRES_ACT_STOP_STREAM, false);
    }
    p->requested = false;
    p->stream_open = false;
}

static void check_clear(ma_presence_core_t *p, uint32_t now)
{
    if (p->occupied && !p->paused && (uint32_t)(now - p->clear_ref) >= p->cfg.clear_ms) {
        publish_clear(p);
    }
}

void ma_presence_core_init(ma_presence_core_t *p, const ma_pres_cfg_t *cfg, uint32_t now_ms)
{
    memset(p, 0, sizeof(*p));
    if (cfg != NULL) {
        p->cfg = *cfg;
    } else {
        ma_presence_core_cfg_default(&p->cfg);
    }
    p->mode = MA_PRES_MODE_OFF;
    p->cam = MA_PRES_CAM_UNKNOWN;
    p->last_face = now_ms;
    p->clear_ref = now_ms;
    p->last_state = ST_OFF;
}

void ma_presence_core_set_cfg(ma_presence_core_t *p, const ma_pres_cfg_t *cfg, uint32_t now_ms)
{
    p->cfg = *cfg;
    check_clear(p, now_ms);
    finish(p);
}

/* Consent bookkeeping for a mode change; the actions it needs are returned and queued by the caller after any
 * stream stop, so the order on the wire is stop, close, save, ask. */
enum { CA_CLOSE = 1, CA_SAVE_OFF = 2, CA_ASK = 4 };

static unsigned consent_for_mode(ma_presence_core_t *p, ma_pres_mode_t mode)
{
    unsigned acts = 0;
    if (mode == MA_PRES_MODE_OFF) {
        if (p->consent == MA_PRES_CONSENT_PENDING) {
            acts |= CA_CLOSE;
        }
        if (p->consent_mode != MA_PRES_MODE_OFF) {
            acts |= CA_SAVE_OFF;
        }
        p->consent = MA_PRES_CONSENT_NONE;
        p->consent_mode = MA_PRES_MODE_OFF;
        p->prompt_shown = false;
        return acts;
    }
    if (p->consent == MA_PRES_CONSENT_PENDING || p->consent == MA_PRES_CONSENT_DENIED) {
        return 0; /* denied stays denied until OFF; a pending prompt stays up */
    }
    if (p->consent == MA_PRES_CONSENT_NONE && p->consent_mode == mode) {
        p->consent = MA_PRES_CONSENT_GRANTED; /* the restored grant is for this mode: no prompt */
        return 0;
    }
    /* GRANTED for the other mode, or a stale grant: forget it and ask */
    if (p->consent_mode != MA_PRES_MODE_OFF) {
        acts |= CA_SAVE_OFF;
    }
    p->consent_mode = MA_PRES_MODE_OFF;
    p->consent = MA_PRES_CONSENT_PENDING;
    p->prompt_shown = false;
    p->k.asks++;
    return acts | CA_ASK;
}

void ma_presence_core_set_mode(ma_presence_core_t *p, ma_pres_mode_t mode, uint32_t now_ms)
{
    (void)now_ms;
    if (mode == p->mode) {
        return;
    }
    bool was = ma_presence_core_wants_camera(p);
    p->mode = mode;
    unsigned acts = consent_for_mode(p, mode);
    bool now = ma_presence_core_wants_camera(p);
    if (was && !now) {
        emit_stop(p);
        quiesce(p);
    } else if (!was && now) {
        reset_run(p);
        sync_start(p);
    }
    if ((acts & CA_CLOSE) != 0) {
        push(p, MA_PRES_ACT_CONSENT_CLOSE, false);
    }
    if ((acts & CA_SAVE_OFF) != 0) {
        push_save(p, MA_PRES_MODE_OFF);
    }
    if ((acts & CA_ASK) != 0) {
        push(p, MA_PRES_ACT_CONSENT_ASK, false);
    }
    finish(p);
}

void ma_presence_core_restore_consent(ma_presence_core_t *p, ma_pres_mode_t granted_mode)
{
    if (p->consent != MA_PRES_CONSENT_NONE) {
        return;
    }
    p->consent_mode = (granted_mode == MA_PRES_MODE_ON || granted_mode == MA_PRES_MODE_HA) ? granted_mode
                                                                                           : MA_PRES_MODE_OFF;
}

void ma_presence_core_consent_shown(ma_presence_core_t *p, bool shown, uint32_t now_ms)
{
    if (p->consent != MA_PRES_CONSENT_PENDING) {
        return;
    }
    if (shown && !p->prompt_shown) {
        p->prompt_shown = true;
        p->prompt_at = now_ms;
    } else if (!shown) {
        p->prompt_shown = false;
    }
}

void ma_presence_core_consent(ma_presence_core_t *p, bool allow, uint32_t now_ms)
{
    if (p->consent != MA_PRES_CONSENT_PENDING || !p->prompt_shown) {
        return;
    }
    p->prompt_shown = false;
    push(p, MA_PRES_ACT_CONSENT_CLOSE, false);
    if (allow) {
        p->consent = MA_PRES_CONSENT_GRANTED;
        p->consent_mode = p->mode;
        p->k.allows++;
        push_save(p, p->mode);
        reset_run(p);
        sync_start(p);
    } else {
        p->consent = MA_PRES_CONSENT_DENIED;
        p->k.denies++;
    }
    (void)now_ms;
    finish(p);
}

ma_pres_consent_t ma_presence_core_consent_state(const ma_presence_core_t *p)
{
    return p->consent;
}

static void check_consent(ma_presence_core_t *p, uint32_t now)
{
    if (p->consent == MA_PRES_CONSENT_PENDING && p->prompt_shown &&
        (uint32_t)(now - p->prompt_at) >= MA_PRES_CONSENT_TIMEOUT_MS) {
        p->prompt_shown = false;
        p->consent = MA_PRES_CONSENT_DENIED;
        p->k.timeouts++;
        push(p, MA_PRES_ACT_CONSENT_CLOSE, false);
    }
}

void ma_presence_core_set_remote(ma_presence_core_t *p, bool on, uint32_t now_ms)
{
    (void)now_ms;
    bool was = ma_presence_core_wants_camera(p);
    p->remote = on;
    bool now = ma_presence_core_wants_camera(p);
    if (was && !now) {
        emit_stop(p);
        quiesce(p);
    } else if (!was && now) {
        reset_run(p);
        sync_start(p);
    }
    finish(p);
}

void ma_presence_core_set_camera(ma_presence_core_t *p, ma_pres_cam_t cam, uint32_t now_ms)
{
    (void)now_ms;
    p->cam = cam;
    if (!usable(p)) {
        /* No module, or the start failed: the stream is not running, so there is nothing to stop. */
        p->requested = false;
        p->stream_open = false;
        quiesce(p);
    } else {
        sync_start(p);
    }
    finish(p);
}

void ma_presence_core_stream(ma_presence_core_t *p, bool open, uint32_t now_ms)
{
    (void)now_ms;
    p->stream_open = open;
    if (!open) {
        p->requested = false;
        reset_run(p);
    }
    finish(p);
}

void ma_presence_core_sample(ma_presence_core_t *p, bool face, uint32_t now_ms)
{
    if (!ma_presence_core_wants_camera(p) || !usable(p)) {
        return;
    }
    if (p->paused) {
        p->k.paused_ignored++;
        return;
    }
    p->k.samples++;
    check_clear(p, now_ms);
    /* a run ends only when no face was seen for longer than miss_ms */
    if (p->run_valid && (uint32_t)(now_ms - p->last_face) > p->cfg.miss_ms) {
        reset_run(p);
    }
    if (!face) {
        finish(p);
        return;
    }
    p->k.faces++;
    if (!p->run_valid) {
        p->run_valid = true;
        p->run_confirmed = false;
        p->run_start = now_ms;
        p->run_gap_valid = p->last_face_valid;
        p->run_gap_ref = p->last_face;
        /* the screen wakes on the first face of a run (04-20 bench: waiting for the confirmation left the screen
         * black for seconds); only the published state waits for occupy_ms */
        if (!p->run_gap_valid || (uint32_t)(p->run_start - p->run_gap_ref) >= p->cfg.wake_gap_ms) {
            p->k.wakes++;
            push(p, MA_PRES_ACT_WAKE, false);
        }
    }
    p->last_face = now_ms;
    p->last_face_valid = true;
    p->clear_ref = now_ms;
    if (!p->run_confirmed && (uint32_t)(now_ms - p->run_start) >= p->cfg.occupy_ms) {
        p->run_confirmed = true;
        if (!p->occupied) {
            p->occupied = true;
            p->k.occupied++;
            push(p, MA_PRES_ACT_PUBLISH, true);
        }
    }
    finish(p);
}

void ma_presence_core_turn(ma_presence_core_t *p, bool active, uint32_t now_ms)
{
    if (active == p->paused) {
        return;
    }
    if (active) {
        p->paused = true;
        p->pause_stop = p->cfg.pause == MA_PRES_PAUSE_STOP;
        reset_run(p);
        if (p->pause_stop) {
            emit_stop(p);
        }
    } else {
        p->paused = false;
        p->pause_stop = false;
        p->clear_ref = now_ms; /* the clear countdown was frozen; it restarts here */
        reset_run(p);
        sync_start(p);
        if (ma_presence_core_wants_camera(p) && usable(p) && streaming(p)) {
            p->k.discards++;
            push(p, MA_PRES_ACT_DISCARD_FRAMES, false);
        }
    }
    finish(p);
}

void ma_presence_core_tick(ma_presence_core_t *p, uint32_t now_ms)
{
    check_consent(p, now_ms);
    check_clear(p, now_ms);
    finish(p);
}

size_t ma_presence_core_take_actions(ma_presence_core_t *p, ma_pres_act_t *out, size_t cap)
{
    size_t n = 0;
    while (n < cap && p->q_len > 0) {
        out[n++] = p->q[p->q_head];
        p->q_head = (uint8_t)((p->q_head + 1) % MA_PRES_QUEUE_MAX);
        p->q_len--;
    }
    return n;
}

int ma_presence_format_mapres(const ma_presence_core_t *p, uint32_t boot_s, char *out, size_t cap)
{
    const ma_pres_counters_t *k = &p->k;
    int n = snprintf(out, cap,
                     "MAPRES boot_s=%lu samples=%lu faces=%lu paused_ignored=%lu stream_starts=%lu "
                     "stream_stops=%lu discards=%lu occupied=%lu clear=%lu wakes=%lu asks=%lu allows=%lu denies=%lu "
                     "timeouts=%lu",
                     (unsigned long)boot_s, (unsigned long)k->samples, (unsigned long)k->faces,
                     (unsigned long)k->paused_ignored, (unsigned long)k->stream_starts,
                     (unsigned long)k->stream_stops, (unsigned long)k->discards, (unsigned long)k->occupied,
                     (unsigned long)k->clear, (unsigned long)k->wakes, (unsigned long)k->asks,
                     (unsigned long)k->allows, (unsigned long)k->denies, (unsigned long)k->timeouts);
    if (n < 0 || (size_t)n >= cap) {
        return -1;
    }
    return n;
}
