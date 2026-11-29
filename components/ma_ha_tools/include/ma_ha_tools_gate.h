/*
 * ma_ha_tools_gate: the SAFE-02 gate for the on-device agent's Home Assistant tool calls (D-13,
 * refined by D-20). Pure: cJSON and libc only, no IDF header, so tools/ci/test_ma_ha_tools_host.py
 * compiles it on the host.
 *
 * HA's HassTurnOn / HassTurnOff intents match their target inside HA by name, area, floor and
 * domain, and the on/off handler also locks, unlocks, opens and closes lock and cover entities. A
 * device-side "which domain is that entity" check cannot be exact, so the gate rewrites the domain
 * slot to the allowed domains and lets HA do the matching inside them: an entity of a switched-off
 * domain cannot match, whatever name, alias or area the model used.
 *
 * Four switches (ma_ha_gate_flags_t). The fourth gates the indirect actuators script, scene,
 * button, input_button and automation, so running, pressing or enabling one of them cannot be used
 * to operate a lock, alarm panel or cover while every switch is off. Automations that react to the
 * state of other exposed entities are outside the device's view: Assist exposure and docs/AGENT.md
 * are the second layer.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    bool allow_locks;    /* lock */
    bool allow_alarm;    /* alarm_control_panel */
    bool allow_covers;   /* cover */
    bool allow_scripts;  /* script, scene, button, input_button, automation */
} ma_ha_gate_flags_t;

/* One tool from tools/list: its exact name and whether its input schema has a "domain" property. */
typedef struct {
    const char *name;
    bool has_domain;
} ma_ha_gate_tool_t;

typedef enum {
    MA_HA_GATE_OK = 0,      /* send out_args */
    MA_HA_GATE_READ,        /* a read tool: send out_args, never gated */
    MA_HA_GATE_BLOCKED,     /* refused by a switch (or by the fail-closed rule for slotless tools) */
    MA_HA_GATE_NOT_LISTED,  /* the name is not byte-exactly in the listed set */
    MA_HA_GATE_BAD_ARGS,    /* arguments are not a JSON object, a domain is not a string or an
                               array of strings, a domain is not a plain lower-case name, the key
                               is duplicated, or the rewrite does not fit out_args */
    MA_HA_GATE_NO_SNAPSHOT  /* a domain slot with no explicit domain, no snapshot and a switch off */
} ma_ha_gate_verdict_t;

/*
 * Decide one tool call, in this order:
 *   1 tool byte-exactly in listed, else NOT_LISTED
 *   2 args parse as a JSON object, else BAD_ARGS
 *   3 read tools (GetLiveContext, GetDateTime, HassGet*, after the first "__") are READ
 *   4 owning-domain prefix (text before the first "__") of a gated domain whose switch is off is BLOCKED
 *   5 tools with a domain slot: domain becomes the lower-cased provided domains intersected with the
 *     allowed set (snapshot domains minus the domains of every switched-off gate); an absent (or
 *     empty array) domain becomes the whole allowed set; an empty result is BLOCKED; no snapshot and
 *     any switch off and no explicit domain is NO_SNAPSHOT; without a snapshot an explicit domain
 *     list passes minus the refused gated domains
 *   6 other tools: unchanged when every switch is on, otherwise only the fixed safe set, else BLOCKED
 *
 * OK and READ write the arguments to send (compact JSON, re-serialised by cJSON) into out_args.
 * BLOCKED writes the first gated domain it refused into blocked_domain ("" when none; blocked_domain
 * may be NULL). out_args is "" on every refusal. snapshot_domains may be NULL when n_domains is 0.
 * flags NULL means every switch off.
 */
ma_ha_gate_verdict_t ma_ha_gate_check(const char *tool, const char *args_json,
                                      const ma_ha_gate_tool_t *listed, size_t n_listed,
                                      const char *const *snapshot_domains, size_t n_domains,
                                      const ma_ha_gate_flags_t *flags, char *out_args, size_t out_cap,
                                      char *blocked_domain, size_t bd_cap);

/* True when domain (any case) is gated and its switch is off. flags NULL means every switch off. */
bool ma_ha_gate_switch_off_for(const char *domain, const ma_ha_gate_flags_t *flags);

#ifdef __cplusplus
}
#endif
