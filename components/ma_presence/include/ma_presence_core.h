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
 *
 * Consent (D-13, D-14, D-19; closes T-REV-WR05): the camera is wanted only after an on-device Allow. A change of
 * the mode to ON or HA with no grant for that mode queues CONSENT_ASK and the state is `ask`; the 30 s answer
 * window runs only while the prompt is reported visible (ma_presence_core_consent_shown). Deny or the timeout
 * gives `denied` and leaves the camera off until the mode is set to OFF. CONSENT_SAVE with a granted_mode other
 * than OFF is queued by ma_presence_core_consent(allow) and by nothing else, so no network-side input can
 * persist a grant. A change between ON and HA forgets the grant and asks again.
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
    uint32_t wake_gap_ms;  /* no face sample for this long before a new face wakes the screen (10000) */
    ma_pres_pause_t pause; /* default STOP */
} ma_pres_cfg_t;

typedef enum {
    MA_PRES_ACT_START_STREAM = 1,
    MA_PRES_ACT_STOP_STREAM,
    MA_PRES_ACT_DISCARD_FRAMES, /* drop frames captured before the resume, before the next detection */
    MA_PRES_ACT_PUBLISH,        /* `occupied` is the state to publish; published once per transition */
    MA_PRES_ACT_WAKE,           /* screen wake only: no sound, no text */
    MA_PRES_ACT_STATE,          /* the web state name changed: read ma_presence_core_state_name() */
    MA_PRES_ACT_CONSENT_ASK,    /* show the on-device prompt */
    MA_PRES_ACT_CONSENT_CLOSE,  /* take the prompt down */
    MA_PRES_ACT_CONSENT_SAVE    /* store `granted_mode` (an ma_pres_mode_t); MA_PRES_MODE_OFF = forget the grant */
} ma_pres_act_kind_t;

typedef struct {
    ma_pres_act_kind_t kind;
    bool occupied;        /* meaningful for MA_PRES_ACT_PUBLISH only */
    uint8_t granted_mode; /* meaningful for MA_PRES_ACT_CONSENT_SAVE only */
} ma_pres_act_t;

typedef enum {
    MA_PRES_CONSENT_NONE = 0, /* no prompt open, nothing granted for the current mode (mode OFF, or not asked yet) */
    MA_PRES_CONSENT_PENDING,  /* asked, waiting for the on-device answer */
    MA_PRES_CONSENT_GRANTED,
    MA_PRES_CONSENT_DENIED    /* Deny or timeout: camera off until the mode is set to OFF */
} ma_pres_consent_t;

/* The answer window runs while the prompt is visible; a tick at shown + this denies. */
#define MA_PRES_CONSENT_TIMEOUT_MS 30000u

typedef struct {
    uint32_t samples, faces, paused_ignored, stream_starts, stream_stops, discards, occupied, clear, wakes;
    uint32_t asks, allows, denies, timeouts;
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
    ma_pres_consent_t consent;
    ma_pres_mode_t consent_mode; /* the mode a grant is held for (OFF = none); mirrors the stored NVS value */
    bool prompt_shown;           /* the owner reported the prompt visible */
    uint32_t prompt_at;          /* when it became visible */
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
/* A change of mode may queue CONSENT_ASK / CONSENT_CLOSE / CONSENT_SAVE; the same mode again does nothing. */
void ma_presence_core_set_mode(ma_presence_core_t *p, ma_pres_mode_t mode, uint32_t now_ms);
/* Boot only, before the first set_mode: the grant read from storage (ON or HA; anything else means none). */
void ma_presence_core_restore_consent(ma_presence_core_t *p, ma_pres_mode_t granted_mode);
/* The owner reports the prompt visible (true) or hidden (false). Visible starts the answer window, hidden stops it. */
void ma_presence_core_consent_shown(ma_presence_core_t *p, bool shown, uint32_t now_ms);
/* The on-device answer. Acts only while a prompt is pending and visible. The ONLY input that grants (D-19). */
void ma_presence_core_consent(ma_presence_core_t *p, bool allow, uint32_t now_ms);
ma_pres_consent_t ma_presence_core_consent_state(const ma_presence_core_t *p);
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

/* off, wait, clear, occupied, nocam, error, ask, denied (UI-SPEC wire contract). */
const char *ma_presence_core_state_name(const ma_presence_core_t *p);
/* Mode wants it AND consent is granted. */
bool ma_presence_core_wants_camera(const ma_presence_core_t *p);

/*
 * `MAPRES boot_s=<n> samples=<n> faces=<n> paused_ignored=<n> stream_starts=<n> stream_stops=<n>
 *  discards=<n> occupied=<n> clear=<n> wakes=<n> asks=<n> allows=<n> denies=<n> timeouts=<n>` on one line. Counters only. Returns the length, or -1.
 */
int ma_presence_format_mapres(const ma_presence_core_t *p, uint32_t boot_s, char *out, size_t cap);

#ifdef __cplusplus
}
#endif
#endif
