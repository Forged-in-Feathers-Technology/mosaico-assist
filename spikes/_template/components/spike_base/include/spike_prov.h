/*
 * Pure-C parts of the one-shot provisioning exchange of the spike apps: the bounded line
 * reader, the strict parser of the one JSON line, the constant-time nonce check and the
 * nonce generator. No ESP-IDF header is used here, so tools of the repository compile this
 * file on the host (spikes/_template/host) and test it with hostile input.
 *
 * Wire format: ONE line of JSON ended by '\n', at most SPIKE_PROV_LINE_MAX bytes:
 *   {"nonce":"123456","url_http":"...","url_https":"...","token":"...","ca_pem":"...",
 *    "helper_name":"...","allow_call":true}
 * "nonce" is required. The other keys are optional, each at most once; every string fits
 * its field (one byte is kept for the NUL), a longer one is refused, not cut. Unknown keys,
 * nested values, null and numbers are refused. After a refusal the result struct is zero.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define SPIKE_NONCE_LEN 6
#define SPIKE_PROV_LINE_MAX 8192
#define SPIKE_URL_MAX 192
#define SPIKE_TOKEN_MAX 512
#define SPIKE_CA_MAX 4096
#define SPIKE_NAME_MAX 64

/* The configuration the host hands over. Lives in RAM only. */
typedef struct {
    char url_http[SPIKE_URL_MAX];
    char url_https[SPIKE_URL_MAX];
    char token[SPIKE_TOKEN_MAX];
    char ca_pem[SPIKE_CA_MAX];
    char helper_name[SPIKE_NAME_MAX];
    bool allow_call;
} spike_config_t;

typedef enum {
    SPIKE_PROV_OK = 0,
    SPIKE_PROV_E_ARG,         /* NULL pointer, or an expected nonce that is not 6 digits */
    SPIKE_PROV_E_SYNTAX,      /* not the JSON subset above, or trailing bytes */
    SPIKE_PROV_E_TOO_LONG,    /* a string does not fit its field */
    SPIKE_PROV_E_DUPLICATE,   /* a key twice */
    SPIKE_PROV_E_UNKNOWN_KEY, /* a key that is not in the list */
    SPIKE_PROV_E_TYPE,        /* a string where a boolean belongs, or the other way round */
    SPIKE_PROV_E_NONCE        /* missing, malformed or different: one code, so no oracle */
} spike_prov_status_t;

/* Parse `len` bytes at `line` (no terminator) into `out`, check the nonce against
 * `expected` (SPIKE_NONCE_LEN digits). On any status but OK `out` is all zero. */
spike_prov_status_t spike_prov_parse(const char *line, size_t len, const char *expected,
                                     spike_config_t *out);

/* Constant-time equality of two byte strings of the same length n. */
bool spike_ct_equal(const void *a, const void *b, size_t n);

/* Overwrite memory so that the compiler cannot drop the write. */
void spike_zero(void *p, size_t n);

/* One 32-bit random word to a 6-digit nonce without modulo bias. Returns false (and
 * writes nothing) when `r` falls in the biased tail: draw again. `out` holds 7 bytes. */
bool spike_nonce_from_random(uint32_t r, char out[SPIKE_NONCE_LEN + 1]);

/* Bounded line reader: feed received bytes in any chunking. */
typedef struct {
    char *buf;
    size_t cap;
    size_t len;
} spike_line_t;

typedef enum {
    SPIKE_LINE_MORE = 0, /* no newline yet */
    SPIKE_LINE_DONE,     /* buf[0..len) is the line, without "\n" or "\r\n" */
    SPIKE_LINE_TOO_LONG  /* more than cap bytes without a newline */
} spike_line_status_t;

/* Consumes bytes from data[0..n) up to and including the first '\n'; `consumed` tells how
 * many were used (the caller drops the rest: the exchange is one line). Never writes past
 * cap bytes. */
spike_line_status_t spike_line_feed(spike_line_t *line, const char *data, size_t n,
                                    size_t *consumed);

#ifdef __cplusplus
}
#endif
