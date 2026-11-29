/*
 * ma_ha_tools_snapshot: the bounded picture of the Assist-exposed home (D-16) and the read-tool line
 * (UI-03, RESEARCH Open Q6). Pure: cJSON and libc only, no IDF header, so tools/ci/test_ma_ha_tools_host.py
 * compiles it on the host against the committed GetLiveContext fixture.
 *
 * Input shape (docs/evidence/phase3/probe/README.md): the text block of a GetLiveContext answer is
 * itself a JSON string {"result": "<text>"} with no "success" key (a bare text is accepted too). The
 * text is one header line, then one entry per entity, each starting "- " at column 0 on its first
 * key; the keys are names, domain, state, optional areas and attributes (a nested block, dropped).
 * States may be single-quoted or "[[value]]"; names repeat across entries. An entry with no name or
 * no plain domain is skipped whole, never kept partly.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>

#include "ma_ha_tools_line.h"

#ifdef __cplusplus
extern "C" {
#endif

#define MA_HA_SNAP_MAX_ENTRIES 512   /* entries stored; more are counted in total only */
#define MA_HA_SNAP_MAX_DOMAINS 48
#define MA_HA_SNAP_DOMAIN_CAP  24

typedef struct {
    char name[40];    /* UTF-8, cut on a code-point boundary, control bytes replaced by spaces */
    char area[24];
    char domain[MA_HA_SNAP_DOMAIN_CAP];   /* lower case [a-z0-9_] */
    char state[20];
} ma_ha_snap_entry_t;

typedef struct {
    size_t count;                     /* entries stored */
    size_t total;                     /* valid entries seen, stored or not */
    size_t n_domains;
    bool domains_overflow;            /* more distinct domains than MA_HA_SNAP_MAX_DOMAINS */
    char domains[MA_HA_SNAP_MAX_DOMAINS][MA_HA_SNAP_DOMAIN_CAP];   /* from EVERY valid entry */
    ma_ha_snap_entry_t entries[MA_HA_SNAP_MAX_ENTRIES];
} ma_ha_snapshot_t;   /* about 56 KB: keep it in PSRAM */

/* Parse text (len bytes, not necessarily NUL-terminated) into *out, replacing its content. Returns
 * the number of valid entries seen (out->total), 0 for an empty or non-matching text, -1 for a NULL
 * argument. The domain set is built from the whole text, not from the stored entries. */
int ma_ha_snapshot_parse(const char *text, size_t len, ma_ha_snapshot_t *out);

/*
 * Format the stored entries for the agent: "domain: name (area) = state" per line, whole entries
 * only, lock, alarm_control_panel and cover entries first, then the rest in text order. When any
 * valid entry is left out the output ends with a line "+N more, use GetLiveContext". The output is
 * NUL-terminated and fits cap bytes (cap >= 64). Returns the length, or -1 for a bad argument or a
 * cap that is too small.
 */
int ma_ha_snapshot_format(const ma_ha_snapshot_t *s, char *out, size_t cap);

/* Pointers to the distinct domains of the snapshot (into s), at most max. Returns how many. */
size_t ma_ha_snapshot_domains(const ma_ha_snapshot_t *s, const char **out, size_t max);

/*
 * The read line of one GetLiveContext call: exactly one entity gives kind read, name = the entity
 * name, outcome = its state; several give name = the filter (the name, area, floor or domain
 * argument, else "devices") and outcome "N found"; none give "none found". result_text is the
 * content text of the answer (wrapped or bare). False when out or result_text is NULL.
 */
bool ma_ha_snapshot_read_line(const char *args_json, const char *result_text, ma_ha_line_t *out);

#ifdef __cplusplus
}
#endif
