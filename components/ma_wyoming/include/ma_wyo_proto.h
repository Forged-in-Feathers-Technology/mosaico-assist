// SPDX-License-Identifier: Apache-2.0
/*
 * Wyoming wire header parser (plan 04-02), ported from spike 05. No IDF header, so the host test
 * compiles the real source.
 *
 * A Wyoming message is one JSON header line ended by a newline, then `data_length` bytes of JSON
 * data, then `payload_length` bytes of payload (wyoming 1.10.2, wyoming/event.py). Everything is
 * bounded: a header, data or payload over its limit is refused and never buffered, so a bad sender
 * cannot exhaust memory.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define MA_WYO_PORT 10700
#define MA_WYO_VERSION "1.10.2" /* the wyoming release Home Assistant speaks (spike 05) */

#define MA_WYO_MAX_HEADER 1024  /* bytes of a header line, newline excluded */
#define MA_WYO_MAX_DATA 65536   /* data_length above this closes the connection */
#define MA_WYO_MAX_PAYLOAD 65536 /* payload_length above this closes the connection */
#define MA_WYO_KEEP_DATA 512    /* data bytes kept per message; a longer data block is read and dropped */

typedef enum {
    MA_WYO_OK = 0,
    MA_WYO_BAD = 1,    /* not a header this device understands: close the connection */
    MA_WYO_LENGTH = 2, /* header, data or payload over its bound: close the connection */
} ma_wyo_status_t;

typedef struct {
    char type[40];           /* "unknown" when the type is not a lowercase word with dashes */
    uint32_t data_length;
    uint32_t payload_length;
} ma_wyo_header_t;

/* Parse one header line (`len` bytes, no newline). Strict: one object, the three keys it needs at
 * most once, lengths as plain non-negative integers within the bounds above. */
ma_wyo_status_t ma_wyo_parse_header(const char *line, size_t len, ma_wyo_header_t *out);
