/* Host harness for components/ma_presence/ma_presence_core.c: one command per line on stdin, actions on stdout.
 *   mode <t> <off|on|ha>   remote <t> <0|1>   cam <t> <ok|none|error>   stream <t> <0|1>
 *   face <t> <0|1>   turn <t> <0|1>   tick <t>   cfg <occupy> <clear> <gap> <stop|hold> [miss]
 *   restore <off|on|ha>   shown <t> <0|1>   consent <t> <allow|deny>
 *   state   wants   mapres
 * Output: ACT START_STREAM | ACT STOP_STREAM | ACT DISCARD | ACT PUBLISH <occupied|clear> | ACT WAKE |
 *         ACT CONSENT_ASK | ACT CONSENT_CLOSE | ACT CONSENT_SAVE <off|on|ha> |
 *         STATE <name> | MAPRES ... (WANTS <0|1> for the `wants` verb only). */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ma_presence_core.h"

static void drain(ma_presence_core_t *p)
{
    ma_pres_act_t a[MA_PRES_QUEUE_MAX];
    size_t n = ma_presence_core_take_actions(p, a, MA_PRES_QUEUE_MAX);
    for (size_t i = 0; i < n; i++) {
        switch (a[i].kind) {
        case MA_PRES_ACT_START_STREAM: puts("ACT START_STREAM"); break;
        case MA_PRES_ACT_STOP_STREAM: puts("ACT STOP_STREAM"); break;
        case MA_PRES_ACT_DISCARD_FRAMES: puts("ACT DISCARD"); break;
        case MA_PRES_ACT_PUBLISH: puts(a[i].occupied ? "ACT PUBLISH occupied" : "ACT PUBLISH clear"); break;
        case MA_PRES_ACT_WAKE: puts("ACT WAKE"); break;
        case MA_PRES_ACT_STATE: printf("STATE %s\n", ma_presence_core_state_name(p)); break;
        case MA_PRES_ACT_CONSENT_ASK: puts("ACT CONSENT_ASK"); break;
        case MA_PRES_ACT_CONSENT_CLOSE: puts("ACT CONSENT_CLOSE"); break;
        case MA_PRES_ACT_CONSENT_SAVE:
            printf("ACT CONSENT_SAVE %s\n", a[i].granted_mode == MA_PRES_MODE_ON ? "on"
                                             : a[i].granted_mode == MA_PRES_MODE_HA ? "ha" : "off");
            break;
        }
    }
}

int main(void)
{
    ma_presence_core_t p;
    ma_pres_cfg_t cfg;
    ma_presence_core_cfg_default(&cfg);
    ma_presence_core_init(&p, &cfg, 0);
    uint32_t last = 0;
    char line[256];
    while (fgets(line, sizeof(line), stdin) != NULL) {
        char verb[32] = "", arg[32] = "";
        unsigned long t = 0, c = 0, g = 0, m = 0;
        char word[32] = "";
        int n = sscanf(line, "%31s", verb);
        if (n != 1) {
            continue;
        }
        if (strcmp(verb, "cfg") == 0) {
            const int got = sscanf(line, "%*s %lu %lu %lu %31s %lu", &t, &c, &g, word, &m);
            if (got != 4 && got != 5) {
                fprintf(stderr, "bad cfg\n");
                return 2;
            }
            if (got == 5) {
                cfg.miss_ms = (uint32_t)m;
            }
            cfg.occupy_ms = (uint32_t)t;
            cfg.clear_ms = (uint32_t)c;
            cfg.wake_gap_ms = (uint32_t)g;
            cfg.pause = strcmp(word, "hold") == 0 ? MA_PRES_PAUSE_HOLD : MA_PRES_PAUSE_STOP;
            ma_presence_core_set_cfg(&p, &cfg, last);
        } else if (strcmp(verb, "restore") == 0) {
            if (sscanf(line, "%*s %31s", arg) != 1) {
                fprintf(stderr, "bad restore\n");
                return 2;
            }
            ma_presence_core_restore_consent(&p, strcmp(arg, "on") == 0 ? MA_PRES_MODE_ON
                                                 : strcmp(arg, "ha") == 0 ? MA_PRES_MODE_HA : MA_PRES_MODE_OFF);
        } else if (strcmp(verb, "state") == 0) {
            printf("STATE %s\n", ma_presence_core_state_name(&p));
        } else if (strcmp(verb, "wants") == 0) {
            printf("WANTS %d\n", ma_presence_core_wants_camera(&p) ? 1 : 0);
        } else if (strcmp(verb, "mapres") == 0) {
            char out[256];
            if (ma_presence_format_mapres(&p, last / 1000, out, sizeof(out)) < 0) {
                return 3;
            }
            puts(out);
        } else if (sscanf(line, "%*s %lu %31s", &t, arg) >= 1) {
            uint32_t now = (uint32_t)t;
            int v = atoi(arg);
            last = now;
            if (strcmp(verb, "mode") == 0) {
                ma_presence_core_set_mode(&p, strcmp(arg, "on") == 0 ? MA_PRES_MODE_ON
                                                : strcmp(arg, "ha") == 0 ? MA_PRES_MODE_HA : MA_PRES_MODE_OFF, now);
            } else if (strcmp(verb, "remote") == 0) {
                ma_presence_core_set_remote(&p, v != 0, now);
            } else if (strcmp(verb, "cam") == 0) {
                ma_presence_core_set_camera(&p, strcmp(arg, "ok") == 0 ? MA_PRES_CAM_OK
                                                 : strcmp(arg, "none") == 0 ? MA_PRES_CAM_NONE : MA_PRES_CAM_ERROR, now);
            } else if (strcmp(verb, "stream") == 0) {
                ma_presence_core_stream(&p, v != 0, now);
            } else if (strcmp(verb, "face") == 0) {
                ma_presence_core_sample(&p, v != 0, now);
            } else if (strcmp(verb, "turn") == 0) {
                ma_presence_core_turn(&p, v != 0, now);
            } else if (strcmp(verb, "shown") == 0) {
                ma_presence_core_consent_shown(&p, v != 0, now);
            } else if (strcmp(verb, "consent") == 0) {
                ma_presence_core_consent(&p, strcmp(arg, "allow") == 0, now);
            } else if (strcmp(verb, "tick") == 0) {
                ma_presence_core_tick(&p, now);
            } else {
                fprintf(stderr, "unknown verb %s\n", verb);
                return 2;
            }
        } else {
            fprintf(stderr, "bad line %s", line);
            return 2;
        }
        drain(&p);
    }
    return 0;
}
