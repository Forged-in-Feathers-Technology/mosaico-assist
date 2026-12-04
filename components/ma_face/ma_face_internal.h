/* Shared between the ma_face source files. Not a public header. */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "display_service.h"
#include "esp_err.h"
#include "lvgl.h"

#include "ma_face.h"
#include "ma_face_model.h"

/** Skip mode: start the stub baseline producer. D-08 mode: no-op. */
esp_err_t ma_face_baseline_start(void);

/* ---- ma_face_anim.c: eye geometry and per-state animation (LVGL task only) ---- */

#define MA_FACE_EYE_W 96
#define MA_FACE_EYE_X_LEFT 96
#define MA_FACE_EYE_X_RIGHT 288

/* Create the two brows on `screen` (hidden) and remember the eyes. The eyes are already built
 * at the idle shape. */
bool ma_face_anim_build(lv_obj_t *screen, lv_obj_t *eye_left, lv_obj_t *eye_right);
/* Stop the previous state's animations, morph to the new state's shape and start its motion.
 * At most one loop animation plus the morph (and in idle a blink and a gaze drift) run. */
void ma_face_anim_enter(ma_face_state_t state, uint32_t now_ms);
/* Idle blink and gaze scheduling; call from the 16 ms tick. */
void ma_face_anim_tick(uint32_t now_ms);
/* One blink now (cancel: "eyes return to idle with one 200 ms blink"); idle only. */
void ma_face_anim_blink_now(void);

/* Presence glance: both eyes up 16 px over 200 ms, hold 1,500 ms, back over 400 ms. No-op unless the eyes
 * are idle and showing (not held, not paused). Returns whether it started. */
bool ma_face_anim_look_up(void);
/* Stage pause (OFF, DOT_ONLY): stop every eye animation and ignore state entries; resuming re-enters the
 * last state. Independent of ma_face_anim_hold (Homie). */
void ma_face_anim_pause(bool pause, uint32_t now_ms);

/* While Homie shows, the eyes are hidden: stop their animations and ignore state entries. Releasing
 * closes the eyes to pills and opens them to `state` over 160 ms. LVGL task only. */
void ma_face_anim_hold(bool hold, ma_face_state_t state, uint32_t now_ms);

/* ---- ma_face_homie.c: the on-device agent's face (LVGL task only) ---- */

typedef enum {
    MA_FACE_HOMIE_IDLE_HOLD = 0, /* after an Agent answer, caption still visible: idle blink */
    MA_FACE_HOMIE_THINKING,      /* look-around, mouth flat */
    MA_FACE_HOMIE_SPEAKING,      /* bounce 420 ms, mouth in phase */
    MA_FACE_HOMIE_SCREEN,        /* the agent screen's homie widget: idle blink only (plan 04-18) */
} ma_face_homie_mode_t;

/* Show Homie with its box origin at (x, y) on `parent`, in `mode`. The six objects are created on the
 * first call and kept (hidden) afterwards; a different parent moves them there. A call with an unchanged
 * x, y and mode while shown does nothing. A fresh show in a face mode settles in from y +16 over 200 ms.
 * Returns false when the objects could not be created (the eyes stay). */
bool ma_face_homie_show(lv_obj_t *parent, int32_t x, int32_t y, ma_face_homie_mode_t mode);
/* Hide Homie and stop its animations. When it sits on a screen other than the face, it moves back to
 * the face screen first: call this before deleting an agent screen. */
void ma_face_homie_hide(void);
bool ma_face_homie_visible(void);
/* The face screen: where hide() returns the objects to. */
void ma_face_homie_set_home(lv_obj_t *face_screen);
/* Idle blink schedule (idle-hold and screen modes only); call from the 16 ms tick. */
void ma_face_homie_tick(uint32_t now_ms);
/* The agent screen's homie widget is up: the face must not move or hide Homie meanwhile (ma_face_screen.c). */
bool ma_face_screen_homie_active(void);
/* The agent screen gave Homie back (ma_face_homie_hide): if the face still wants it, put it on the face again
 * (ma_face.c, LVGL task). */
void ma_face_homie_restore(void);

/* ---- ma_face_icons.c: the microphone, drawn from primitives ---- */

typedef struct {
    lv_obj_t *box;
    lv_obj_t *parts[4]; /* capsule, cradle arc, stem, base */
    lv_obj_t *slash;
    lv_point_precise_t slash_pts[2]; /* lv_line keeps the pointer */
    int32_t size;
    lv_color_t glyph;
    lv_color_t slash_color;
    lv_color_t backdrop;
} ma_face_icon_t;

/* A square `size` px icon at (x, y) on `parent`: capsule 16 x 28 radius 8, cradle arc with a 4 px
 * stroke, stem 4 x 8, base 16 x 4 and a 4 px slash corner to corner, all scaled from a 40 px box.
 * `backdrop` is what the icon fades into. Returns false when an object could not be created. */
bool ma_face_icon_create(ma_face_icon_t *icon, lv_obj_t *parent, int32_t x, int32_t y,
                         int32_t size, uint32_t glyph_rgb, uint32_t slash_rgb,
                         uint32_t backdrop_rgb);
void ma_face_icon_show_slash(ma_face_icon_t *icon, bool shown);
/* Fade by mixing the colours towards the backdrop: no opacity layer is allocated. 0..255. */
void ma_face_icon_set_level(ma_face_icon_t *icon, int32_t level);

/* ---- ma_face_strip.c: the control strip (LVGL task only) ---- */

typedef struct {
    void (*on_mute)(bool muted, void *ctx);
    void (*on_volume)(int pct, bool final, void *ctx);
    void *ctx;
} ma_face_strip_cbs_t;

/* Build the strip on `screen`, hidden below the screen edge (y 480). */
bool ma_face_strip_build(lv_obj_t *screen);
void ma_face_strip_set_cbs(const ma_face_strip_cbs_t *cbs);
/* Slide in (220 ms ease-out) or out. Showing restarts the 5,000 ms no-touch timer. */
void ma_face_strip_show(bool show, uint32_t now_ms);
/* The strip is on screen or sliding in: the touch recogniser uses this. */
bool ma_face_strip_wanted(void);
/* A touch began inside the strip: restart the no-touch timer. */
void ma_face_strip_touched(uint32_t now_ms);
/* Hides the strip after 5,000 ms without touch. */
void ma_face_strip_tick(uint32_t now_ms);
/* Update the widgets without calling back. */
void ma_face_strip_set_volume(int pct);
void ma_face_strip_set_muted(bool muted);

/* ---- ma_face_overlay.c: timer chip and card, camera dot, sleep stages (LVGL task only) ---- */

/* Create the chip, the camera dot and the stage cover on the top layer of `disp`, all hidden, and the 1 s
 * lv_timer. Wrapped in the overlay.pre / overlay.post memory marks. False when an object could not be made. */
bool ma_face_overlay_build(lv_display_t *disp);
/* A new timer snapshot: shows or hides the chip, rebuilds the card when its row count changed, closes it
 * when no timer is left. `now_ms` is lv_tick_get(). */
void ma_face_overlay_set_timers(const ma_face_timers_t *t, uint32_t now_ms);
/* The camera stream state. */
void ma_face_overlay_set_dot(bool stream_open);
/* Burn-in minutes of the dot, the card's 5,000 ms timeout; call from the 16 ms tick. */
void ma_face_overlay_tick(uint32_t now_ms);
/* Is (x, y) inside the visible chip plus its 12 px extended click area (and its top edge)? */
bool ma_face_overlay_chip_hit(int32_t x, int32_t y);
/* Open the card (needs a tracked timer), or close it. Opening restarts the 5,000 ms timeout. */
void ma_face_overlay_card_set(bool open, uint32_t now_ms);
bool ma_face_overlay_card_is_open(void);
/* Render a stage: brightness ramps, panel, cover, chip. The face's own animation pause is the caller's
 * (ma_face_overlay_stage_pauses_face). */
void ma_face_overlay_set_stage(ma_face_stage_t s);
ma_face_stage_t ma_face_overlay_stage(void);
/* True while the face must not draw or animate: DOT_ONLY from the start, OFF once its fade has ended. */
bool ma_face_overlay_stage_pauses_face(void);

/* The camera consent prompt (plan 05-08, D-13): 8 objects on the top layer, above the stage cover and below the
 * chip and the camera dot, built on open and deleted on close. Opening closes the timer card. */
void ma_face_overlay_consent_set(bool open, uint32_t now_ms);
bool ma_face_overlay_consent_is_open(void);

/* ---- ma_face_screen.c: the agent screen renderer (plan 04-17, LVGL task only except where noted) ---- */

/* Remember the session and the face screen the renderer returns to. Call once the face screen exists. */
void ma_face_screen_attach(display_service_session_handle_t session, lv_obj_t *face_screen);
/* Apply the pending show, box start and hide; call from the face tick, session lock held. */
void ma_face_screen_tick(uint32_t now_ms);
