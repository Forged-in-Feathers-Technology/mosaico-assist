// SPDX-License-Identifier: Apache-2.0
/*
 * Wyoming connection core (plan 04-02): one byte-driven state machine per TCP connection. No IDF
 * header, no allocation of its own, no socket: the caller (plan 04-13) reads bytes and passes them
 * to ma_wyo_conn_feed, and supplies the three operations below.
 *
 * What the device says over Wyoming is exactly three messages: info (answer to describe), pong
 * (answer to ping) and played (after an announcement finished playing). It never sends microphone
 * audio, wake, transcript or pipeline events, and it never produces a chime or any sound of its own
 * (D-01): announcement audio only flows in, through ops.audio.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "ma_wyo_proto.h"

typedef enum {
    MA_WYO_EVT_DESCRIBE = 0,
    MA_WYO_EVT_PING,
    MA_WYO_EVT_RUN_SATELLITE,
    MA_WYO_EVT_PAUSE_SATELLITE,
    MA_WYO_EVT_AUDIO_START,
    MA_WYO_EVT_AUDIO_STOP,
    MA_WYO_EVT_TIMER_STARTED,
    MA_WYO_EVT_TIMER_UPDATED,
    MA_WYO_EVT_TIMER_CANCELLED,
    MA_WYO_EVT_TIMER_FINISHED,
    MA_WYO_EVT_OTHER,
} ma_wyo_evt_kind_t;

typedef struct {
    ma_wyo_evt_kind_t kind;
    /* AUDIO_START: the format HA announced; 0 for a field HA did not send. */
    uint32_t rate;
    uint8_t width, channels;
    /* TIMER_*: timer_id is cut to 63 bytes and timer_name to 47, both on a UTF-8 boundary.
     * total_seconds is 0 when HA sent none or a non-positive one (the timer core ignores a start
     * with 0). is_active is true for TIMER_STARTED and the sent value for TIMER_UPDATED. */
    char timer_id[64];
    char timer_name[48];
    uint32_t total_seconds;
    bool is_active;
} ma_wyo_evt_t;

typedef struct {
    /* Send `len` bytes to the peer. Return 0 when all were sent, non-zero on failure (the
     * connection is then closed). */
    int (*write)(void *ctx, const char *bytes, size_t len);
    /* A complete message was received. `e` is valid only during the call. */
    void (*event)(void *ctx, const ma_wyo_evt_t *e);
    /* Announcement PCM bytes (s16le as sent), delivered between AUDIO_START and AUDIO_STOP in the
     * pieces they arrive in, never buffered here. */
    void (*audio)(void *ctx, const uint8_t *pcm, size_t bytes);
} ma_wyo_conn_ops_t;

typedef struct {
    uint32_t unknown;     /* messages of a type this device does not use */
    uint32_t oversize;    /* header, data or payload over its bound (connection closed) */
    uint32_t chunks;      /* audio chunks received inside an announcement */
    uint32_t audio_bytes; /* announcement bytes handed to ops.audio */
    uint32_t bad;         /* header not understood (connection closed) */
} ma_wyo_conn_counters_t;

typedef enum {
    MA_WYO_FEED_OK = 0,
    MA_WYO_FEED_CLOSE = 1, /* close the socket: over a bound, malformed, or a write failed */
} ma_wyo_feed_t;

typedef enum { MA_WYO_ST_HEADER = 0, MA_WYO_ST_DATA, MA_WYO_ST_PAYLOAD } ma_wyo_state_t;

typedef struct {
    ma_wyo_conn_ops_t ops;
    void *ctx;
    char name[48];
    ma_wyo_state_t state;
    bool closed;
    bool in_audio;
    bool data_cut; /* the data block was longer than MA_WYO_KEEP_DATA */
    char hdr[MA_WYO_MAX_HEADER];
    size_t hdr_len;
    ma_wyo_header_t h;
    char data[MA_WYO_KEEP_DATA];
    uint32_t data_got;
    uint32_t payload_got;
    char out[1024]; /* one reply is assembled here and sent with a single ops.write */
    ma_wyo_conn_counters_t counters;
} ma_wyo_conn_t;

/* `satellite_name` is copied (cut to 47 bytes) and is what the info reply declares. */
void ma_wyo_conn_init(ma_wyo_conn_t *c, const char *satellite_name, const ma_wyo_conn_ops_t *ops, void *ctx);

/* Consume `len` received bytes, in any split. Replies and events happen inside this call, in wire
 * order, so a ping between two audio chunks is answered before the next chunk is consumed. After
 * MA_WYO_FEED_CLOSE every further call also returns CLOSE. */
ma_wyo_feed_t ma_wyo_conn_feed(ma_wyo_conn_t *c, const uint8_t *bytes, size_t len);

/* Tell HA an announcement finished playing. 0 on success. */
int ma_wyo_conn_send_played(ma_wyo_conn_t *c);
