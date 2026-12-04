// SPDX-License-Identifier: Apache-2.0
/*
 * Who may talk to the Wyoming listener, and what the device calls itself (plan 04-02, D-23).
 * Pure functions: the socket glue (plan 04-13) resolves the Local Home Assistant host, calls these,
 * and counts refusals. A refusal is never logged with the peer's address.
 *
 * IPv4 values are in network byte order exactly as lwIP's ip4_addr_t.addr holds them: the bytes
 * a.b.c.d sit in memory in that order, whatever the host endianness. 0 means "no address".
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define MA_WYO_MAX_CONNECTIONS 2 /* HA keeps the satellite connection and may open a probe beside it */

/* Split the host out of a Home Assistant base URL: `http://` or `https://`, then the host up to the
 * first `:` `/` `?` or `#`. False for another scheme, an empty or over-long host, a `user@host`
 * authority, an IPv6 literal or a malformed port. `host` receives the host text; `*ipv4_or_0` the
 * address when the host is a dotted-quad literal, else 0 (the glue must resolve the name).
 * `ipv4_or_0` may be NULL. */
bool ma_wyo_url_host(const char *url, char *host, size_t cap, uint32_t *ipv4_or_0);

/* D-23: a peer is allowed only when its IPv4 equals the resolved IPv4 of the Local HA address.
 * 0 is never allowed (an empty Local address, an unresolved host, or a non-IPv4 peer). */
bool ma_wyo_peer_allowed(uint32_t peer_ipv4, uint32_t ha_ipv4);

typedef enum {
    MA_WYO_ADMIT_OK = 0,
    MA_WYO_ADMIT_PEER = 1, /* not the Local HA address */
    MA_WYO_ADMIT_FULL = 2, /* already MA_WYO_MAX_CONNECTIONS live connections */
} ma_wyo_admit_t;

/* The peer check comes first, then the live-connection limit. */
ma_wyo_admit_t ma_wyo_admit(unsigned live, bool allowed);

/* "Mosaico Assist XXXX" and "mosaico-assist-xxxx" from the last two MAC bytes, so two devices on
 * one network never collide (RESEARCH Pitfall 9). Both are always NUL-terminated (cut if short). */
void ma_wyo_device_name(const uint8_t mac[6], char *name, size_t ncap, char *host, size_t hcap);

/* The Wyoming satellite state shown in Settings and sent on the Settings wire (UI-SPEC). */
typedef enum { MA_WYO_SAT_OFF = 0, MA_WYO_SAT_WAITING, MA_WYO_SAT_ADDED } ma_wyo_sat_state_t;

const char *ma_wyo_sat_state_name(ma_wyo_sat_state_t s);

/* D-16: seconds to wait before the next mDNS registration try, given `fails` earlier failed tries
 * counted from the delay after the first failure: delay(0)=5, delay(1)=15, delay(2)=60 and 60 from
 * then on (one try a minute at most). */
uint32_t ma_wyo_mdns_retry_delay_s(uint32_t fails);

/* True when a failed mDNS registration is to be tried again: `fails` failed tries so far (0 = none,
 * always due), the last try at `last_try_s`, the clock at `now_s`. The wait is
 * delay(fails - 1), so the first retry follows the first failure by 5 s. A clock that went
 * backwards (now before last) counts as due. */
bool ma_wyo_mdns_retry_due(uint32_t fails, int64_t last_try_s, int64_t now_s);
