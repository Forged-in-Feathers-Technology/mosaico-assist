// SPDX-License-Identifier: Apache-2.0
/*
 * ma_wyoming: the Wyoming satellite service (plan 04-13). mDNS advertisement under a per-device
 * name, the TCP 10700 listener that admits only the Local Home Assistant host (D-23), at most two
 * connection tasks, and the announcement pool in PSRAM. The pure rules live in ma_wyo_conn.c,
 * ma_wyo_ingest.c and ma_wyo_peer.c (plan 04-02); this file is the socket glue.
 *
 * Callbacks run on a connection task: they must only post to the hub's queue and return (no LVGL,
 * no audio, nothing that waits on another subsystem). The service never plays a sound of its own
 * (D-01): an announcement's audio is only what Home Assistant sent.
 */
#pragma once

#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"
#include "ma_wyo_conn.h"
#include "ma_wyo_peer.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    /* timer-started / -updated / -cancelled / -finished, with the parsed fields. e is valid only
     * during the call. May be NULL (events are dropped). */
    void (*on_timer)(const ma_wyo_evt_t *e, void *ctx);
    /* An announcement is held whole in memory: read it with ma_wyoming_announce_read(id, ...) and
     * end it with ma_wyoming_announce_finished(id, played). May be NULL (the slot is released at
     * once and nothing is played). */
    void (*on_announce_ready)(uint32_t id, uint32_t rate, uint32_t samples, void *ctx);
    /* A READY announcement that was never started is gone (its connection closed, or a newer
     * announcement displaced it). The slot is already released. May be NULL. */
    void (*on_announce_cancel)(uint32_t id, void *ctx);
    void *ctx;
} ma_wyoming_cbs_t;

/* Store the callbacks (copied; cbs may be NULL) and start the listener task. Returns at once: the
 * task waits for Wi-Fi, then brings up mDNS and the socket. Call once, after the voice service and
 * the HA link. ESP_ERR_INVALID_STATE on a second call, ESP_ERR_NO_MEM when no task could be made. */
esp_err_t ma_wyoming_start(const ma_wyoming_cbs_t *cbs);

/* off: no Wi-Fi, the listener is not running, or there is no usable Local address.
 * waiting: listening, no run-satellite received since boot. added: run-satellite received. */
ma_wyo_sat_state_t ma_wyoming_state(void);

/* "Mosaico Assist XXXX", valid after ma_wyoming_start. */
const char *ma_wyoming_device_name(void);

/* One line, counts only, no address:
 * MAWYO accepts=<n> refused_peer=<n> refused_full=<n> conns=<n> announces=<n> dropped_samples=<n>
 * dropped_announcements=<n> timers=<n> unknown=<n>. Returns snprintf's length. */
int ma_wyoming_format_mawyo(char *out, size_t cap);

/* Copy up to `samples` samples of announcement `id` into out (the first read starts it). Returns
 * the number copied, 0 at the end or for an unknown id. Holds the pool lock only for the copy. */
size_t ma_wyoming_announce_read(uint32_t id, int16_t *out, size_t samples);

/* Playback of `id` ended or it was discarded: release its slot. When `played` is true and the
 * connection that delivered it is still open, `played` is written to Home Assistant. */
void ma_wyoming_announce_finished(uint32_t id, bool played);

#ifdef __cplusplus
}
#endif
