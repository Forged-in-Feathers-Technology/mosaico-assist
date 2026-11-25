/* Host harness for components/spike_base/spike_prov.c, compiled by
 * spikes/_template/host/test_spike_prov_host.py. Reads raw bytes on stdin (so that NUL and
 * control bytes can be tested), prints one result line on stdout. Test data only.
 *
 *   harness parse NONCE          stdin = the line; prints status and each field as hex
 *   harness line CAP CHUNK       stdin = the byte stream, fed CHUNK bytes at a time
 *   harness nonce R              R = a 32-bit number; prints the nonce or "retry"
 *   harness ct HEXA HEXB         constant-time compare of two equal-length hex strings
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "spike_prov.h"

static size_t read_all(unsigned char *buf, size_t cap)
{
    size_t n = 0, got;
    while (n < cap && (got = fread(buf + n, 1, cap - n, stdin)) > 0) {
        n += got;
    }
    return n;
}

static void print_hex(const char *name, const char *s, size_t n)
{
    printf(" %s=", name);
    for (size_t i = 0; i < n; ++i) {
        printf("%02x", (unsigned char)s[i]);
    }
}

static int all_zero(const void *p, size_t n)
{
    const unsigned char *b = p;
    for (size_t i = 0; i < n; ++i) {
        if (b[i] != 0) {
            return 0;
        }
    }
    return 1;
}

static size_t unhex(const char *hex, unsigned char *out, size_t cap)
{
    size_t n = strlen(hex) / 2;
    if (n > cap) {
        n = cap;
    }
    for (size_t i = 0; i < n; ++i) {
        unsigned v;
        sscanf(hex + 2 * i, "%2x", &v);
        out[i] = (unsigned char)v;
    }
    return n;
}

int main(int argc, char **argv)
{
    if (argc >= 3 && strcmp(argv[1], "parse") == 0) {
        static unsigned char in[SPIKE_PROV_LINE_MAX + 64];
        const size_t n = read_all(in, sizeof in);
        spike_config_t cfg;
        memset(&cfg, 0xA5, sizeof cfg); /* the parser must not rely on a clean struct */
        const spike_prov_status_t st = spike_prov_parse((const char *)in, n, argv[2], &cfg);
        printf("status=%d zero=%d", (int)st, all_zero(&cfg, sizeof cfg));
        print_hex("url_http", cfg.url_http, strlen(cfg.url_http));
        print_hex("url_https", cfg.url_https, strlen(cfg.url_https));
        print_hex("token", cfg.token, strlen(cfg.token));
        print_hex("ca_pem", cfg.ca_pem, strlen(cfg.ca_pem));
        print_hex("helper_name", cfg.helper_name, strlen(cfg.helper_name));
        printf(" allow_call=%d\n", cfg.allow_call ? 1 : 0);
        return 0;
    }
    if (argc >= 4 && strcmp(argv[1], "line") == 0) {
        const size_t cap = (size_t)strtoul(argv[2], NULL, 10);
        const size_t chunk = (size_t)strtoul(argv[3], NULL, 10);
        static unsigned char in[SPIKE_PROV_LINE_MAX * 2 + 64];
        const size_t n = read_all(in, sizeof in);
        /* canaries on both sides of the buffer show a write past cap */
        unsigned char *raw = malloc(cap + 32);
        memset(raw, 0xCC, cap + 32);
        spike_line_t line = {(char *)raw + 16, cap, 0};
        spike_line_status_t st = SPIKE_LINE_MORE;
        size_t used = 0;
        while (used < n && st == SPIKE_LINE_MORE) {
            size_t take = n - used < chunk ? n - used : chunk, consumed = 0;
            st = spike_line_feed(&line, (const char *)in + used, take, &consumed);
            used += consumed;
        }
        int canary_ok = 1;
        for (size_t i = 0; i < 16; ++i) {
            canary_ok &= raw[i] == 0xCC && raw[16 + cap + i] == 0xCC;
        }
        printf("status=%d used=%zu len=%zu canary=%d", (int)st, used, line.len, canary_ok);
        print_hex("line", line.buf, st == SPIKE_LINE_DONE ? line.len : 0);
        printf("\n");
        free(raw);
        return 0;
    }
    if (argc >= 3 && strcmp(argv[1], "nonce") == 0) {
        char out[SPIKE_NONCE_LEN + 2] = "xxxxxxx";
        if (spike_nonce_from_random((uint32_t)strtoull(argv[2], NULL, 10), out)) {
            printf("nonce=%s\n", out);
        } else {
            printf("retry=1 untouched=%d\n", strcmp(out, "xxxxxxx") == 0);
        }
        return 0;
    }
    if (argc >= 4 && strcmp(argv[1], "ct") == 0) {
        unsigned char a[64], b[64];
        const size_t na = unhex(argv[2], a, sizeof a), nb = unhex(argv[3], b, sizeof b);
        printf("equal=%d\n", na == nb && spike_ct_equal(a, b, na) ? 1 : 0);
        return 0;
    }
    fprintf(stderr, "usage\n");
    return 2;
}
