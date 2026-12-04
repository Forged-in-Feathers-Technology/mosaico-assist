// SPDX-License-Identifier: Apache-2.0
/* Wyoming peer admission and device naming (plan 04-02). See ma_wyo_peer.h. */
#include "ma_wyo_peer.h"

#include <stdio.h>
#include <string.h>

static bool scheme_len(const char *url, size_t *len)
{
    static const char *const schemes[] = {"http://", "https://"};
    for (size_t k = 0; k < 2; k++) {
        const size_t n = strlen(schemes[k]);
        size_t j = 0;
        for (; j < n; j++) {
            char ch = url[j];
            if (ch >= 'A' && ch <= 'Z') {
                ch = (char)(ch - 'A' + 'a');
            }
            if (ch != schemes[k][j]) {
                break;
            }
        }
        if (j == n) {
            *len = n;
            return true;
        }
    }
    return false;
}

/* A dotted-quad literal a.b.c.d (each part 1 to 3 digits, 0 to 255): bytes in memory order. */
static bool parse_ipv4(const char *s, uint32_t *out)
{
    uint8_t b[4];
    const char *p = s;
    for (int part = 0; part < 4; part++) {
        unsigned v = 0;
        int digits = 0;
        while (*p >= '0' && *p <= '9' && digits < 4) {
            v = v * 10 + (unsigned)(*p - '0');
            p++;
            digits++;
        }
        if (digits == 0 || digits > 3 || v > 255) {
            return false;
        }
        b[part] = (uint8_t)v;
        if (part < 3) {
            if (*p != '.') {
                return false;
            }
            p++;
        }
    }
    if (*p != '\0') {
        return false;
    }
    memcpy(out, b, 4);
    return true;
}

bool ma_wyo_url_host(const char *url, char *host, size_t cap, uint32_t *ipv4_or_0)
{
    if (ipv4_or_0 != NULL) {
        *ipv4_or_0 = 0;
    }
    if (host != NULL && cap > 0) {
        host[0] = '\0';
    }
    size_t sl;
    if (url == NULL || host == NULL || cap == 0 || !scheme_len(url, &sl)) {
        return false;
    }
    const char *h = url + sl;
    size_t n = 0;
    while (h[n] != '\0' && h[n] != ':' && h[n] != '/' && h[n] != '?' && h[n] != '#') {
        if (h[n] == '@' || h[n] == '[' || h[n] == ']' || h[n] == ' ') {
            return false; /* userinfo, an IPv6 literal or a space: not a plain host */
        }
        n++;
    }
    if (n == 0 || n >= cap) {
        return false;
    }
    if (h[n] == ':') { /* a port: 1 to 5 digits, then the end or a path */
        size_t d = 0;
        while (h[n + 1 + d] >= '0' && h[n + 1 + d] <= '9') {
            d++;
        }
        const char after = h[n + 1 + d];
        if (d == 0 || d > 5 || (after != '\0' && after != '/' && after != '?' && after != '#')) {
            return false;
        }
    }
    memcpy(host, h, n);
    host[n] = '\0';
    uint32_t ip = 0;
    if (parse_ipv4(host, &ip) && ipv4_or_0 != NULL) {
        *ipv4_or_0 = ip;
    }
    return true;
}

bool ma_wyo_peer_allowed(uint32_t peer_ipv4, uint32_t ha_ipv4)
{
    return peer_ipv4 != 0 && ha_ipv4 != 0 && peer_ipv4 == ha_ipv4;
}

ma_wyo_admit_t ma_wyo_admit(unsigned live, bool allowed)
{
    if (!allowed) {
        return MA_WYO_ADMIT_PEER;
    }
    return live >= MA_WYO_MAX_CONNECTIONS ? MA_WYO_ADMIT_FULL : MA_WYO_ADMIT_OK;
}

void ma_wyo_device_name(const uint8_t mac[6], char *name, size_t ncap, char *host, size_t hcap)
{
    if (name != NULL && ncap > 0) {
        snprintf(name, ncap, "Mosaico Assist %02X%02X", mac[4], mac[5]);
    }
    if (host != NULL && hcap > 0) {
        snprintf(host, hcap, "mosaico-assist-%02x%02x", mac[4], mac[5]);
    }
}

const char *ma_wyo_sat_state_name(ma_wyo_sat_state_t s)
{
    switch (s) {
    case MA_WYO_SAT_WAITING:
        return "waiting";
    case MA_WYO_SAT_ADDED:
        return "added";
    case MA_WYO_SAT_OFF:
    default:
        return "off";
    }
}

uint32_t ma_wyo_mdns_retry_delay_s(uint32_t fails)
{
    return fails == 0 ? 5u : (fails == 1 ? 15u : 60u);
}

bool ma_wyo_mdns_retry_due(uint32_t fails, int64_t last_try_s, int64_t now_s)
{
    if (fails == 0 || now_s < last_try_s) {
        return true;
    }
    return now_s - last_try_s >= (int64_t)ma_wyo_mdns_retry_delay_s(fails - 1);
}
