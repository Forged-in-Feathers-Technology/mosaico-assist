// SPDX-License-Identifier: Apache-2.0
#include "ma_ha_tools_gate.h"

#include <limits.h>
#include <stdio.h>
#include <string.h>

#include "cJSON.h"

/* A Home Assistant domain is at most this long and made of [a-z0-9_]. */
#define DOMAIN_MAX 63

typedef enum { SW_LOCKS, SW_ALARM, SW_COVERS, SW_SCRIPTS } sw_t;

/* The gated domains and the switch of each. script, scene, button, input_button and automation share
 * the fourth switch: they are the indirect actuators (D-20 floor, widened). */
static const struct {
    const char *domain;
    sw_t sw;
} GATED[] = {
    {"lock", SW_LOCKS},
    {"alarm_control_panel", SW_ALARM},
    {"cover", SW_COVERS},
    {"script", SW_SCRIPTS},
    {"scene", SW_SCRIPTS},
    {"button", SW_SCRIPTS},
    {"input_button", SW_SCRIPTS},
    {"automation", SW_SCRIPTS},
};
#define N_GATED (sizeof GATED / sizeof GATED[0])

/* Tools without a domain slot that stay allowed while any switch is off: none of them can reach a
 * gated domain. Anything not named here is refused (fail closed). Compared on the intent part. */
static const char *const SAFE_SLOTLESS[] = {
    "HassLightSet",       "HassClimateSetTemperature", "HassSetVolume",    "HassSetVolumeRelative",
    "HassMediaPause",     "HassMediaUnpause",          "HassMediaNext",    "HassMediaPrevious",
    "HassMediaPlayerMute", "HassMediaPlayerUnmute",    "HassMediaSearchAndPlay",
    "HassListAddItem",    "HassListCompleteItem",      "HassListRemoveItem",
    "HassBroadcast",      "HassCancelAllTimers",
};
#define N_SAFE (sizeof SAFE_SLOTLESS / sizeof SAFE_SLOTLESS[0])

static char lower(char c)
{
    return (c >= 'A' && c <= 'Z') ? (char)(c - 'A' + 'a') : c;
}

static bool eq_nocase(const char *a, const char *b)
{
    for (; *a != '\0' && *b != '\0'; ++a, ++b) {
        if (lower(*a) != lower(*b)) {
            return false;
        }
    }
    return *a == '\0' && *b == '\0';
}

static bool switch_on(const ma_ha_gate_flags_t *f, sw_t sw)
{
    if (f == NULL) {
        return false;
    }
    switch (sw) {
    case SW_LOCKS: return f->allow_locks;
    case SW_ALARM: return f->allow_alarm;
    case SW_COVERS: return f->allow_covers;
    case SW_SCRIPTS: return f->allow_scripts;
    }
    return false;
}

static bool any_switch_off(const ma_ha_gate_flags_t *f)
{
    return !(switch_on(f, SW_LOCKS) && switch_on(f, SW_ALARM) && switch_on(f, SW_COVERS) &&
             switch_on(f, SW_SCRIPTS));
}

static int gated_index(const char *domain)
{
    if (domain == NULL) {
        return -1;
    }
    for (size_t i = 0; i < N_GATED; ++i) {
        if (eq_nocase(domain, GATED[i].domain)) {
            return (int)i;
        }
    }
    return -1;
}

bool ma_ha_gate_switch_off_for(const char *domain, const ma_ha_gate_flags_t *flags)
{
    const int g = gated_index(domain);
    return g >= 0 && !switch_on(flags, GATED[g].sw);
}

/* The intent part of a tool name: the text after the first "__", else the whole name. */
static const char *intent_part(const char *tool)
{
    const char *sep = strstr(tool, "__");
    return sep != NULL ? sep + 2 : tool;
}

/* The owning domain (text before the first "__") into buf; "" when there is none or it is too long. */
static void owning_domain(const char *tool, char *buf, size_t cap)
{
    const char *sep = strstr(tool, "__");
    buf[0] = '\0';
    if (sep == NULL || (size_t)(sep - tool) >= cap) {
        return;
    }
    memcpy(buf, tool, (size_t)(sep - tool));
    buf[sep - tool] = '\0';
}

static bool is_read_intent(const char *intent)
{
    return strcmp(intent, "GetLiveContext") == 0 || strcmp(intent, "GetDateTime") == 0 ||
           strncmp(intent, "HassGet", 7) == 0;
}

static bool is_safe_slotless(const char *intent)
{
    for (size_t i = 0; i < N_SAFE; ++i) {
        if (strcmp(intent, SAFE_SLOTLESS[i]) == 0) {
            return true;
        }
    }
    return false;
}

/* Serialise item compactly into out. False (and out "") when it does not fit. */
static bool emit(cJSON *item, char *out, size_t cap)
{
    out[0] = '\0';
    if (cap < 3 || cap > (size_t)INT_MAX) {
        return false;
    }
    if (!cJSON_PrintPreallocated(item, out, (int)cap, false)) {
        out[0] = '\0';
        return false;
    }
    return true;
}

static void set_bd(char *bd, size_t cap, const char *value)
{
    if (bd != NULL && cap > 0) {
        snprintf(bd, cap, "%s", value != NULL ? value : "");
    }
}

/* Lower-case src into dst as a plain domain name ([a-z0-9_], 1..DOMAIN_MAX). False otherwise. */
static bool plain_domain(const char *src, char *dst)
{
    size_t n = 0;
    if (src == NULL) {
        return false;
    }
    for (; src[n] != '\0'; ++n) {
        const char c = lower(src[n]);
        if (n >= DOMAIN_MAX || !((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_')) {
            return false;
        }
        dst[n] = c;
    }
    dst[n] = '\0';
    return n > 0;
}

static bool array_has(const cJSON *arr, const char *s)
{
    const cJSON *it = NULL;
    cJSON_ArrayForEach(it, arr)
    {
        if (cJSON_IsString(it) && it->valuestring != NULL && strcmp(it->valuestring, s) == 0) {
            return true;
        }
    }
    return false;
}

static bool in_snapshot(const char *const *snap, size_t n, const char *domain)
{
    for (size_t i = 0; i < n; ++i) {
        char buf[DOMAIN_MAX + 1];
        if (snap[i] != NULL && plain_domain(snap[i], buf) && strcmp(buf, domain) == 0) {
            return true;
        }
    }
    return false;
}

typedef enum { DOM_ABSENT, DOM_GIVEN, DOM_BAD } dom_state_t;

/*
 * Read args.domain. A key that equals "domain" in any case but not exactly, or an exact key given
 * twice, is DOM_BAD: cJSON would read the first and a downstream parser the last, so the gate could
 * rewrite one value while HA acts on another. DOM_GIVEN fills *prov with an array of the lower-cased,
 * de-duplicated domains (owned by the caller). An empty array counts as absent.
 */
static dom_state_t read_domain(const cJSON *args, cJSON **prov)
{
    int exact = 0;
    const cJSON *it = NULL;
    *prov = NULL;
    cJSON_ArrayForEach(it, args)
    {
        if (it->string != NULL && eq_nocase(it->string, "domain")) {
            if (strcmp(it->string, "domain") != 0) {
                return DOM_BAD;
            }
            ++exact;
        }
    }
    if (exact > 1) {
        return DOM_BAD;
    }
    const cJSON *d = cJSON_GetObjectItemCaseSensitive(args, "domain");
    if (d == NULL) {
        return DOM_ABSENT;
    }
    cJSON *list = cJSON_CreateArray();
    if (list == NULL) {
        return DOM_BAD;
    }
    dom_state_t st = DOM_GIVEN;
    char buf[DOMAIN_MAX + 1];
    if (cJSON_IsString(d)) {
        if (!plain_domain(d->valuestring, buf)) {
            st = DOM_BAD;
        } else {
            cJSON_AddItemToArray(list, cJSON_CreateString(buf));
        }
    } else if (cJSON_IsArray(d)) {
        const cJSON *e = NULL;
        cJSON_ArrayForEach(e, d)
        {
            if (!cJSON_IsString(e) || !plain_domain(e->valuestring, buf)) {
                st = DOM_BAD;
                break;
            }
            if (!array_has(list, buf)) {
                cJSON_AddItemToArray(list, cJSON_CreateString(buf));
            }
        }
        if (st == DOM_GIVEN && cJSON_GetArraySize(list) == 0) {
            st = DOM_ABSENT;
        }
    } else {
        st = DOM_BAD;
    }
    if (st != DOM_GIVEN) {
        cJSON_Delete(list);
        return st;
    }
    *prov = list;
    return DOM_GIVEN;
}

/* Gate a call to a tool with a domain slot. args is rewritten in place. */
static ma_ha_gate_verdict_t gate_slot(cJSON *args, const char *const *snap, size_t n_snap,
                                      const ma_ha_gate_flags_t *flags, char *out, size_t out_cap,
                                      char *bd, size_t bd_cap)
{
    const bool have_snap = snap != NULL && n_snap > 0;
    cJSON *prov = NULL;
    const dom_state_t st = read_domain(args, &prov);
    if (st == DOM_BAD) {
        return MA_HA_GATE_BAD_ARGS;
    }
    cJSON *res = NULL;
    char first_refused[DOMAIN_MAX + 1];
    first_refused[0] = '\0';
    char buf[DOMAIN_MAX + 1];

    if (st == DOM_ABSENT) {
        if (!have_snap) {
            if (any_switch_off(flags)) {
                return MA_HA_GATE_NO_SNAPSHOT;
            }
            /* every switch on and nothing to restrict to: nothing to rewrite */
            return emit(args, out, out_cap) ? MA_HA_GATE_OK : MA_HA_GATE_BAD_ARGS;
        }
        res = cJSON_CreateArray();
        for (size_t i = 0; res != NULL && i < n_snap; ++i) {
            if (!plain_domain(snap[i], buf)) {
                continue;
            }
            if (ma_ha_gate_switch_off_for(buf, flags)) {
                if (first_refused[0] == '\0') {
                    snprintf(first_refused, sizeof first_refused, "%s", buf);
                }
            } else if (!array_has(res, buf)) {
                cJSON_AddItemToArray(res, cJSON_CreateString(buf));
            }
        }
    } else {
        res = cJSON_CreateArray();
        const cJSON *p = NULL;
        cJSON_ArrayForEach(p, prov)
        {
            const char *d = p->valuestring;
            if (res == NULL) {
                break;
            }
            if (ma_ha_gate_switch_off_for(d, flags)) {
                if (first_refused[0] == '\0') {
                    snprintf(first_refused, sizeof first_refused, "%s", d);
                }
            } else if (!have_snap || in_snapshot(snap, n_snap, d)) {
                cJSON_AddItemToArray(res, cJSON_CreateString(d));
            }
        }
        cJSON_Delete(prov);
    }
    if (res == NULL) {
        return MA_HA_GATE_BAD_ARGS;
    }
    if (cJSON_GetArraySize(res) == 0) {
        cJSON_Delete(res);
        set_bd(bd, bd_cap, first_refused);
        return MA_HA_GATE_BLOCKED;
    }
    if (cJSON_GetObjectItemCaseSensitive(args, "domain") != NULL) {
        if (!cJSON_ReplaceItemInObjectCaseSensitive(args, "domain", res)) {
            cJSON_Delete(res);
            return MA_HA_GATE_BAD_ARGS;
        }
    } else if (!cJSON_AddItemToObject(args, "domain", res)) {
        cJSON_Delete(res);
        return MA_HA_GATE_BAD_ARGS;
    }
    return emit(args, out, out_cap) ? MA_HA_GATE_OK : MA_HA_GATE_BAD_ARGS;
}

ma_ha_gate_verdict_t ma_ha_gate_check(const char *tool, const char *args_json,
                                      const ma_ha_gate_tool_t *listed, size_t n_listed,
                                      const char *const *snapshot_domains, size_t n_domains,
                                      const ma_ha_gate_flags_t *flags, char *out_args, size_t out_cap,
                                      char *blocked_domain, size_t bd_cap)
{
    if (out_args == NULL || out_cap == 0) {
        set_bd(blocked_domain, bd_cap, "");
        return MA_HA_GATE_BAD_ARGS;
    }
    out_args[0] = '\0';
    set_bd(blocked_domain, bd_cap, "");

    /* 1: byte-exact listed check */
    const ma_ha_gate_tool_t *entry = NULL;
    for (size_t i = 0; tool != NULL && listed != NULL && i < n_listed; ++i) {
        if (listed[i].name != NULL && strcmp(listed[i].name, tool) == 0) {
            entry = &listed[i];
            break;
        }
    }
    if (entry == NULL) {
        return MA_HA_GATE_NOT_LISTED;
    }

    /* 2: arguments are one JSON object */
    cJSON *args = args_json != NULL ? cJSON_Parse(args_json) : NULL;
    if (args == NULL || !cJSON_IsObject(args)) {
        cJSON_Delete(args);
        return MA_HA_GATE_BAD_ARGS;
    }

    ma_ha_gate_verdict_t v;
    const char *intent = intent_part(tool);
    char owner[DOMAIN_MAX + 1];
    owning_domain(tool, owner, sizeof owner);

    if (is_read_intent(intent)) {
        /* 3: reads are never gated */
        v = emit(args, out_args, out_cap) ? MA_HA_GATE_READ : MA_HA_GATE_BAD_ARGS;
    } else if (ma_ha_gate_switch_off_for(owner, flags)) {
        /* 4: the owning domain is gated and its switch is off */
        char low[DOMAIN_MAX + 1];
        set_bd(blocked_domain, bd_cap, plain_domain(owner, low) ? low : owner);
        v = MA_HA_GATE_BLOCKED;
    } else if (entry->has_domain) {
        /* 5: rewrite the domain slot */
        v = gate_slot(args, snapshot_domains, n_domains, flags, out_args, out_cap, blocked_domain, bd_cap);
    } else if (!any_switch_off(flags) || is_safe_slotless(intent)) {
        /* 6: no slot to narrow: unchanged with every switch on, else only the safe set */
        v = emit(args, out_args, out_cap) ? MA_HA_GATE_OK : MA_HA_GATE_BAD_ARGS;
    } else {
        v = MA_HA_GATE_BLOCKED;
    }
    cJSON_Delete(args);
    if (v != MA_HA_GATE_OK && v != MA_HA_GATE_READ) {
        out_args[0] = '\0';
    }
    return v;
}
