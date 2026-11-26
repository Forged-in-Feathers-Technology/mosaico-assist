// SPDX-License-Identifier: Apache-2.0
/*
 * Spike S5, stage 2 (plan 01-14): the Wyoming wire format, with no ESP-IDF header so that the
 * host test compiles the real source.
 *
 * A Wyoming message is one JSON header line ended by a newline, then `data_length` bytes of
 * JSON data, then `payload_length` bytes of payload (wyoming 1.10.2, wyoming/event.py).
 * Everything here is bounded: a header, data or payload over its limit is refused, never
 * buffered, so a bad sender cannot exhaust memory (T-01-46).
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define WYO_PORT 10700
#define WYO_NAME "mosaico-spike-device"
#define WYO_VERSION "1.10.2" /* the wyoming release the host fake and Home Assistant use */

#define WYO_MAX_HEADER 1024    /* bytes of a header line, newline excluded */
#define WYO_MAX_DATA 65536     /* data_length above this is refused */
#define WYO_MAX_PAYLOAD 65536  /* payload_length above this is refused */
#define WYO_KEEP_DATA 256      /* data bytes kept for the one message that needs them (ping) */
#define WYO_TYPE_MAX 40        /* a message type, with the NUL */
#define WYO_REPLY_MAX 1024     /* room for the largest reply (the info message) */

typedef enum {
    WYO_OK = 0,
    WYO_ERR_BAD = 1,    /* not a header this spike understands: close the connection */
    WYO_ERR_LENGTH = 2, /* header, data or payload over its bound: close the connection */
} wyo_status_t;

typedef enum {
    WYO_RX_OTHER = 0,
    WYO_RX_DESCRIBE,
    WYO_RX_PING,
    WYO_RX_RUN_SATELLITE,
    WYO_RX_AUDIO_START,
    WYO_RX_AUDIO_CHUNK,
    WYO_RX_AUDIO_STOP,
} wyo_rx_t;

typedef struct {
    wyo_rx_t kind;
    char type[WYO_TYPE_MAX]; /* "unknown" when the type is not a lowercase word with dashes */
    uint32_t data_length;
    uint32_t payload_length;
} wyo_header_t;

/* Parse one header line (`len` bytes, no newline). Strict: one object, the three keys it needs
 * at most once, lengths as plain non-negative integers within the bounds above. */
wyo_status_t wyoming_handle_line(const char *line, size_t len, wyo_header_t *out);

/* The JSON data of the `info` message: a satellite section with the name, installed true, a
 * description and a version, and empty program lists. Returns the length, 0 if `cap` is too small. */
size_t wyoming_info_json(char *buf, size_t cap);

/* The bytes to send back for a received message, or 0 when nothing is to be sent:
 *   describe   -> info (header line + data)
 *   ping       -> pong, echoing the text when it is a short plain string, else null
 *   audio-stop -> played
 * `data` holds the first `data_len` bytes of the message data; pass NULL and 0 when the data was
 * longer than what was kept. Returns the length written to `out`, 0 if `cap` is too small. */
size_t wyoming_reply(const wyo_header_t *h, const char *data, size_t data_len, char *out, size_t cap);
