/*
 * Host harness for components/ma_timer, driven by tools/ci/test_ma_timer_host.py.
 * One command per stdin line; after every command the queued actions are drained and printed.
 *
 *   start <t> <id> <total_s> <name|->     update <t> <id> <0|1> <total_s>
 *   cancel <t> <id>                       finish <t> <id>
 *   tick <t>                              ringstart <t> <ring_id>
 *   stop <t>                              view <t>        counters
 *
 * Output: after the actions of each command an "OK" line ends it. "ACT RING_REQUEST <ring_id>", "ACT RING_STOP <ring_id>", "ACT CHANGED",
 *   "VIEW n=<n> ringing=<k> generic=<0|1> ring_name=<name|-> [<name|->:<remaining>:<p|r|d>]..."
 *   (p paused, r running, d due), "COUNTERS untracked=.. unknown=.. invalid=.. dedup=.. dropped=..".
 * Test data only.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ma_timer_core.h"

static void drain(ma_timer_core_t *t)
{
    ma_timer_act_t a[MA_TIMER_ACTIONS_MAX];
    const size_t n = ma_timer_core_take_actions(t, a, MA_TIMER_ACTIONS_MAX);
    for (size_t i = 0; i < n; i++) {
        switch (a[i].kind) {
        case MA_TIMER_ACT_RING_REQUEST:
            printf("ACT RING_REQUEST %u\n", (unsigned)a[i].ring_id);
            break;
        case MA_TIMER_ACT_RING_STOP:
            printf("ACT RING_STOP %u\n", (unsigned)a[i].ring_id);
            break;
        case MA_TIMER_ACT_CHANGED:
            printf("ACT CHANGED\n");
            break;
        }
    }
    printf("OK\n");
}

static void fill(ma_timer_evt_t *e, ma_timer_evt_kind_t kind, const char *id)
{
    memset(e, 0, sizeof *e);
    e->kind = kind;
    snprintf(e->id, sizeof e->id, "%s", id);
}

int main(void)
{
    static ma_timer_core_t core;
    ma_timer_core_init(&core);
    char line[512];
    while (fgets(line, sizeof line, stdin) != NULL) {
        char verb[32] = "", id[200] = "", name[200] = "";
        unsigned long now = 0, a = 0, b = 0;
        ma_timer_evt_t e;
        if (sscanf(line, "%31s", verb) != 1) {
            continue;
        }
        if (strcmp(verb, "start") == 0 && sscanf(line, "%*s %lu %199s %lu %199s", &now, id, &a, name) >= 3) {
            fill(&e, MA_TIMER_EVT_STARTED, id);
            e.total_seconds = (uint32_t)a;
            if (strcmp(name, "-") != 0) {
                strncpy(e.name, name, sizeof e.name - 1);
            }
            ma_timer_core_event(&core, &e, (uint32_t)now);
        } else if (strcmp(verb, "update") == 0 && sscanf(line, "%*s %lu %199s %lu %lu", &now, id, &a, &b) == 4) {
            fill(&e, MA_TIMER_EVT_UPDATED, id);
            e.is_active = a != 0;
            e.total_seconds = (uint32_t)b;
            ma_timer_core_event(&core, &e, (uint32_t)now);
        } else if (strcmp(verb, "cancel") == 0 && sscanf(line, "%*s %lu %199s", &now, id) == 2) {
            fill(&e, MA_TIMER_EVT_CANCELLED, id);
            ma_timer_core_event(&core, &e, (uint32_t)now);
        } else if (strcmp(verb, "finish") == 0 && sscanf(line, "%*s %lu %199s", &now, id) == 2) {
            fill(&e, MA_TIMER_EVT_FINISHED, id);
            ma_timer_core_event(&core, &e, (uint32_t)now);
        } else if (strcmp(verb, "tick") == 0 && sscanf(line, "%*s %lu", &now) == 1) {
            ma_timer_core_tick(&core, (uint32_t)now);
        } else if (strcmp(verb, "ringstart") == 0 && sscanf(line, "%*s %lu %lu", &now, &a) == 2) {
            ma_timer_core_ring_started(&core, (uint32_t)a, (uint32_t)now);
        } else if (strcmp(verb, "stop") == 0 && sscanf(line, "%*s %lu", &now) == 1) {
            ma_timer_core_stop_ringing(&core, (uint32_t)now);
        } else if (strcmp(verb, "view") == 0 && sscanf(line, "%*s %lu", &now) == 1) {
            ma_timer_view_t v;
            ma_timer_core_view(&core, (uint32_t)now, &v);
            printf("VIEW n=%u ringing=%u generic=%d ring_name=%s", v.n, v.ringing, v.ring_generic ? 1 : 0,
                   v.ring_name[0] ? v.ring_name : "-");
            for (unsigned i = 0; i < v.n; i++) {
                printf(" %s:%lu:%c", v.e[i].name[0] ? v.e[i].name : "-", (unsigned long)v.e[i].remaining_s,
                       v.e[i].due ? 'd' : (v.e[i].paused ? 'p' : 'r'));
            }
            printf("\n");
            continue;
        } else if (strcmp(verb, "counters") == 0) {
            const ma_timer_counters_t *c = ma_timer_core_counters(&core);
            printf("COUNTERS untracked=%u unknown=%u invalid=%u dedup=%u dropped=%u\n", (unsigned)c->untracked,
                   (unsigned)c->ignored_unknown, (unsigned)c->ignored_invalid, (unsigned)c->dedup_finished,
                   (unsigned)c->actions_dropped);
            continue;
        } else {
            printf("ERR %s", line);
            continue;
        }
        drain(&core);
    }
    return 0;
}
