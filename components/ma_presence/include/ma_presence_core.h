/*
 * Presence decision core (PRES-01, PRES-02, PRES-04; D-13, D-15, D-19, D-20, D-24).
 *
 * Pure C: no IDF header, no network header, no camera header. The one thing the camera side may tell this
 * core is a single boolean per detection pass (face seen or not), so nothing derived from a frame (box, count,
 * score, size) can reach any output: the outputs are the action kinds below and the counters of MAPRES.
 *
 * Clock: every input carries a monotonic `now_ms`; elapsed time is computed with unsigned subtraction so a
 * 32-bit wrap is harmless. Actions are queued by each input and drained with ma_presence_core_take_actions().
 *
 * Mode rules (D-19, D-20): the device setting is the master. A fresh core is in mode OFF and wants no camera.
 * Mode ON wants the camera. Mode HA wants it only while the remote state is on. A remote change in mode OFF or
 * ON changes nothing. The glue maps the stored `presence_clear_s` (seconds) to cfg.clear_ms (seconds * 1000).
 */
#ifndef MA_PRESENCE_CORE_H
#define MA_PRESENCE_CORE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum { MA_PRES_MODE_OFF = 0, MA_PRES_MODE_ON = 1, MA_PRES_MODE_HA = 2 } ma_pres_mode_t;

/* STOP: close the stream for the length of a voice turn (default, D-24). HOLD: keep it open, pause inference. */
typedef enum { MA_PRES_PAUSE_STOP = 0, MA_PRES_PAUSE_HOLD = 1 } ma_pres_pause_t;

typedef enum {
    MA_PRES_CAM_UNKNOWN = 0, /* not reported yet: a start may be tried */
    MA_PRES_CAM_OK,
    MA_PRES_CAM_NONE,        /* no module in the left slot */
    MA_PRES_CAM_ERROR        /* the start failed: no retry loop */
} ma_pres_cam_t;

typedef struct {
    uint32_t occupy_ms;    /* a run of face samples this long confirms (default 1000) */
    uint32_t miss_ms;      /* a run survives misses until no face for longer than this (default 5000): the
                            * face model only fires while someone looks toward the camera (04-20 bench) */
    uint32_t clear_ms;     /* no face for this long publishes CLEAR (default 120000) */
    uint32_t wake_gap_ms;  /* no face sample for this long before a confirmed face wakes the screen (10000) */
    ma_pres_pause_t pause; /* default STOP */
} ma_pres_cfg_t;

typedef enum {
    MA_PRES_ACT_START_STREAM = 1,
    MA_PRES_ACT_STOP_STREAM,
    MA_PRES_ACT_DISCARD_FRAMES, /* drop frames captured before the resume, before the next detection */
    MA_PRES_ACT_PUBLISH,        /* `occupied` is the state to publish; published once per transition */
    MA_PRES_ACT_WAKE,           /* screen wake only: no sound, no text */
    MA_PRES_ACT_STATE           /* the web state name changed: read ma_presence_core_state_name() */
} ma_pres_act_kind_t;

typedef struct {
    ma_pres_act_kind_t kind;
    bool occupied; /* meaningful for MA_PRES_ACT_PUBLISH only */
} ma_pres_act_t;

typedef struct {
    uint32_t samples, faces, paused_ignored, stream_starts, stream_stops, discards, occupied, clear, wakes;
} ma_pres_counters_t;

#define MA_PRES_QUEUE_MAX 12

typedef struct {
    ma_pres_cfg_t cfg;
    ma_pres_mode_t mode;
    ma_pres_cam_t cam;
    bool remote;
    bool requested;   /* a START_STREAM was emitted and no STOP_STREAM since */
    bool stream_open; /* the glue reported the stream open */
    bool paused;      /* a voice turn is active */
    bool pause_stop;  /* the pause started with the STOP strategy */
    bool occupied;
    bool run_valid;   /* a run of face samples (gaps up to miss_ms) is in progress */
    bool run_confirmed;
    bool last_face_valid;
    bool run_gap_valid;
    uint32_t run_start;
    uint32_t run_gap_ref;  /* last face time before this run started */
    uint32_t last_face;    /* time of the last counted face sample (wake gap reference) */
    uint32_t clear_ref;    /* the clear countdown starts here: last face or the end of a voice turn */
    uint8_t last_state;
    uint8_t q_head, q_len;
    ma_pres_act_t q[MA_PRES_QUEUE_MAX];
    ma_pres_counters_t k;
} ma_presence_core_t;

/* 1000, 5000, 120000, 10000, STOP */
void ma_presence_core_cfg_default(ma_pres_cfg_t *cfg);
/* Mode OFF, no action queued. */
void ma_presence_core_init(ma_presence_core_t *p, const ma_pres_cfg_t *cfg, uint32_t now_ms);
/* Replaces the configuration; a new clear_ms applies from the last face time (may publish CLEAR at once). */
void ma_presence_core_set_cfg(ma_presence_core_t *p, const ma_pres_cfg_t *cfg, uint32_t now_ms);
void ma_presence_core_set_mode(ma_presence_core_t *p, ma_pres_mode_t mode, uint32_t now_ms);
/* The Home Assistant control entity state; honoured only in mode HA. */
void ma_presence_core_set_remote(ma_presence_core_t *p, bool on, uint32_t now_ms);
void ma_presence_core_set_camera(ma_presence_core_t *p, ma_pres_cam_t cam, uint32_t now_ms);
/* The glue reports the real stream state. */
void ma_presence_core_stream(ma_presence_core_t *p, bool open, uint32_t now_ms);
/* One detection pass: true if a face was seen. The only camera-derived input. */
void ma_presence_core_sample(ma_presence_core_t *p, bool face, uint32_t now_ms);
/* A voice turn started (true) or ended (false). */
void ma_presence_core_turn(ma_presence_core_t *p, bool active, uint32_t now_ms);
void ma_presence_core_tick(ma_presence_core_t *p, uint32_t now_ms);

size_t ma_presence_core_take_actions(ma_presence_core_t *p, ma_pres_act_t *out, size_t cap);

/* off, wait, clear, occupied, nocam, error (UI-SPEC wire contract). */
const char *ma_presence_core_state_name(const ma_presence_core_t *p);
bool ma_presence_core_wants_camera(const ma_presence_core_t *p);

/*
 * `MAPRES boot_s=<n> samples=<n> faces=<n> paused_ignored=<n> stream_starts=<n> stream_stops=<n>
 *  discards=<n> occupied=<n> clear=<n> wakes=<n>` on one line. Counters only. Returns the length, or -1.
 */
int ma_presence_format_mapres(const ma_presence_core_t *p, uint32_t boot_s, char *out, size_t cap);

#ifdef __cplusplus
}
#endif
#endif
