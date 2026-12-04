/*
 * Host harness for components/ma_screen, driven by tools/ci/test_ma_screen_host.py. Test data only.
 *
 *   harness arb            commands on stdin, one per line (t is the fake clock in ms):
 *     voice <t> <0|1> <turn>        play <t> <turn> <start|done>
 *     enq <t> <ring|announce|question> <id>     done <t> <item> <id>     cancel <t> <item> <id>
 *     screen <t> <owner> <seconds>  press <t>   tap <t>   tick <t>
 *   After each command: "VERDICT <name> SEQ <n>" (screen only), one "ACT ..." line per queued
 *   action, then "LEVEL <n> SHOWN <0|1>".
 *
 *   harness pwr            init <t> <dim> <off>   cfg <t> <dim> <off>   activity <t>   hold <t> <0|1>
 *                          clear <t>   cam <t> <0|1>   touch <t>   press <t>   wake <t>   tick <t>
 *   After each command: "STAGE <name> CHANGED <0|1> CONSUMED <0|1> INVALID <n>".
 *
 *   harness spec <file>    "OK {json}" or "ERR <text>" (the spec as JSON, strings ASCII)
 *   harness num <v>        ma_screen_fmt_number      harness axis <v>   ma_screen_fmt_axis
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ma_face_model.h"
#include "ma_screen_arbiter.h"
#include "ma_screen_power.h"
#include "ma_screen_spec.h"

static const char *item_name(ma_arb_item_t i)
{
    return i == MA_ARB_ITEM_RING ? "ring" : i == MA_ARB_ITEM_ANNOUNCE ? "announce" : "question";
}

static int item_parse(const char *s, ma_arb_item_t *out)
{
    if (strcmp(s, "ring") == 0) {
        *out = MA_ARB_ITEM_RING;
    } else if (strcmp(s, "announce") == 0) {
        *out = MA_ARB_ITEM_ANNOUNCE;
    } else if (strcmp(s, "question") == 0) {
        *out = MA_ARB_ITEM_QUESTION;
    } else {
        return -1;
    }
    return 0;
}

static const char *hide_name(ma_arb_hide_t h)
{
    switch (h) {
    case MA_ARB_HIDE_EXPIRED:
        return "expired";
    case MA_ARB_HIDE_DISMISSED:
        return "dismissed";
    case MA_ARB_HIDE_PREEMPTED:
        return "preempted";
    default:
        return "replaced";
    }
}

static void drain(ma_arb_t *a)
{
    ma_arb_act_t q[MA_ARB_ACTIONS_MAX];
    const size_t n = ma_arb_take_actions(a, q, MA_ARB_ACTIONS_MAX);
    for (size_t i = 0; i < n; i++) {
        const ma_arb_act_t *x = &q[i];
        switch (x->kind) {
        case MA_ARB_ACT_START_ITEM:
            printf("ACT START_ITEM item=%s id=%u\n", item_name(x->item), (unsigned)x->id);
            break;
        case MA_ARB_ACT_STOP_ITEM:
            printf("ACT STOP_ITEM item=%s id=%u\n", item_name(x->item), (unsigned)x->id);
            break;
        case MA_ARB_ACT_DROPPED:
            printf("ACT DROPPED item=%s id=%u\n", item_name(x->item), (unsigned)x->id);
            break;
        case MA_ARB_ACT_SHOW_SCREEN:
            printf("ACT SHOW_SCREEN seq=%u box=%u\n", (unsigned)x->screen_seq, (unsigned)x->box_ms);
            break;
        case MA_ARB_ACT_HIDE_SCREEN:
            printf("ACT HIDE_SCREEN seq=%u hide=%s\n", (unsigned)x->screen_seq, hide_name(x->hide));
            break;
        case MA_ARB_ACT_START_TURN:
            printf("ACT START_TURN\n");
            break;
        case MA_ARB_ACT_PASS_TO_VOICE:
            printf("ACT PASS_TO_VOICE\n");
            break;
        case MA_ARB_ACT_STOP_RINGING:
            printf("ACT STOP_RINGING id=%u\n", (unsigned)x->id);
            break;
        case MA_ARB_ACT_BOX_START:
            printf("ACT BOX_START seq=%u box=%u\n", (unsigned)x->screen_seq, (unsigned)x->box_ms);
            break;
        }
    }
    printf("LEVEL %d SHOWN %d\n", (int)ma_arb_level(a), ma_arb_screen_shown(a) ? 1 : 0);
}

static int run_arb(void)
{
    ma_arb_t a;
    ma_arb_init(&a);
    char line[256];
    while (fgets(line, sizeof(line), stdin) != NULL) {
        char cmd[16] = "", w1[16] = "", w2[16] = "";
        unsigned t = 0, x = 0, y = 0;
        if (sscanf(line, "%15s", cmd) != 1) {
            continue;
        }
        ma_arb_item_t item;
        if (strcmp(cmd, "voice") == 0) {
            unsigned on = 0;
            if (sscanf(line, "%*s %u %u %u", &t, &on, &x) != 3) {
                return 2;
            }
            ma_arb_voice(&a, on != 0, x, t);
        } else if (strcmp(cmd, "play") == 0) {
            if (sscanf(line, "%*s %u %u %15s", &t, &x, w1) != 3) {
                return 2;
            }
            ma_arb_turn_playback(&a, x, strcmp(w1, "start") == 0, t);
        } else if (strcmp(cmd, "enq") == 0 || strcmp(cmd, "done") == 0 || strcmp(cmd, "cancel") == 0) {
            if (sscanf(line, "%*s %u %15s %u", &t, w1, &x) != 3 || item_parse(w1, &item) != 0) {
                return 2;
            }
            if (cmd[0] == 'e') {
                ma_arb_enqueue(&a, item, x, t);
            } else if (cmd[0] == 'd') {
                ma_arb_item_done(&a, item, x, t);
            } else {
                ma_arb_item_cancel(&a, item, x, t);
            }
        } else if (strcmp(cmd, "screen") == 0) {
            uint32_t seq = 0;
            if (sscanf(line, "%*s %u %u %u", &t, &x, &y) != 3) {
                return 2;
            }
            const ma_arb_verdict_t v = ma_arb_screen_request(&a, x, y, t, &seq);
            printf("VERDICT %s SEQ %u\n", v == MA_ARB_SCREEN_SHOWN ? "SHOWN" : v == MA_ARB_SCREEN_HELD ? "HELD" : "BUSY",
                   (unsigned)seq);
        } else if (strcmp(cmd, "press") == 0 || strcmp(cmd, "tap") == 0) {
            if (sscanf(line, "%*s %u", &t) != 1) {
                return 2;
            }
            ma_arb_input(&a, cmd[0] == 'p' ? MA_ARB_IN_PRESS : MA_ARB_IN_TAP, t);
        } else if (strcmp(cmd, "drop") == 0) {
            if (sscanf(line, "%*s %u", &t) != 1) {
                return 2;
            }
            ma_arb_screen_drop(&a, t);
        } else if (strcmp(cmd, "tick") == 0) {
            if (sscanf(line, "%*s %u", &t) != 1) {
                return 2;
            }
            ma_arb_tick(&a, t);
        } else {
            (void)w2;
            return 2;
        }
        drain(&a);
    }
    return 0;
}

static const char *stage_name(ma_pwr_stage_t s)
{
    return s == MA_PWR_ACTIVE ? "active" : s == MA_PWR_DIM ? "dim" : s == MA_PWR_OFF ? "off" : "dot_only";
}

static int run_pwr(void)
{
    ma_screen_power_t p;
    ma_screen_power_init(&p, (ma_pwr_cfg_t){0, 0}, 0);
    char line[256];
    while (fgets(line, sizeof(line), stdin) != NULL) {
        char cmd[16] = "";
        unsigned t = 0, x = 0, y = 0;
        int consumed = 0;
        if (sscanf(line, "%15s", cmd) != 1) {
            continue;
        }
        if (strcmp(cmd, "init") == 0 || strcmp(cmd, "cfg") == 0) {
            if (sscanf(line, "%*s %u %u %u", &t, &x, &y) != 3) {
                return 2;
            }
            const ma_pwr_cfg_t cfg = {x, y};
            if (cmd[0] == 'i') {
                ma_screen_power_init(&p, cfg, t);
            } else {
                ma_screen_power_set_cfg(&p, cfg);
            }
        } else if (strcmp(cmd, "hold") == 0 || strcmp(cmd, "cam") == 0) {
            if (sscanf(line, "%*s %u %u", &t, &x) != 2) {
                return 2;
            }
            if (cmd[0] == 'h') {
                ma_screen_power_hold(&p, x != 0, t);
            } else {
                ma_screen_power_camera(&p, x != 0, t);
            }
        } else {
            if (sscanf(line, "%*s %u", &t) != 1) {
                return 2;
            }
            if (strcmp(cmd, "activity") == 0) {
                ma_screen_power_activity(&p, t);
            } else if (strcmp(cmd, "clear") == 0) {
                ma_screen_power_presence_clear(&p, t);
            } else if (strcmp(cmd, "touch") == 0) {
                consumed = ma_screen_power_touch(&p, t) ? 1 : 0;
            } else if (strcmp(cmd, "press") == 0) {
                ma_screen_power_press(&p, t);
            } else if (strcmp(cmd, "wake") == 0) {
                ma_screen_power_wake(&p, t);
            } else if (strcmp(cmd, "tick") == 0) {
                ma_screen_power_tick(&p, t);
            } else {
                return 2;
            }
        }
        ma_pwr_stage_t st;
        const int changed = ma_screen_power_take_stage(&p, &st) ? 1 : 0;
        printf("STAGE %s CHANGED %d CONSUMED %d INVALID %u\n", stage_name(st), changed, consumed,
               (unsigned)ma_screen_power_invalid(&p));
    }
    return 0;
}

static void jstr(const char *s)
{
    putchar('"');
    for (; *s != '\0'; s++) {
        if (*s == '"' || *s == '\\') {
            putchar('\\');
        }
        putchar(*s);
    }
    putchar('"');
}

static int run_spec(const char *path)
{
    FILE *f = fopen(path, "rb");
    if (f == NULL) {
        return 2;
    }
    static char buf[16384];
    const size_t n = fread(buf, 1, sizeof(buf), f);
    fclose(f);
    static ma_screen_spec_t sp;
    uint32_t flags = 0;
    char err[MA_SCR_ERR_MAX + 8];
    if (ma_screen_spec_parse(buf, n, ma_face_sanitize, &sp, &flags, err, sizeof(err)) != 0) {
        printf("ERR %s\n", err);
        return 0;
    }
    static const char *const kinds[] = {"text", "list", "number", "chart", "homie"};
    printf("OK {\"kind\":\"%s\",\"flags\":%u,\"seconds\":%u,\"title\":", kinds[sp.kind], (unsigned)flags,
           (unsigned)sp.seconds);
    jstr(sp.title);
    printf(",\"footer\":");
    jstr(sp.footer);
    printf(",\"text\":");
    jstr(sp.text);
    printf(",\"items\":[");
    for (unsigned i = 0; i < sp.n_items; i++) {
        printf("%s[", i ? "," : "");
        jstr(sp.items[i].label);
        putchar(',');
        jstr(sp.items[i].value);
        putchar(']');
    }
    printf("],\"n_items\":%u,\"has_value\":%d,\"value\":%.17g,\"has_range\":%d,\"min\":%.17g,\"max\":%.17g,\"unit\":",
           (unsigned)sp.n_items, sp.has_value ? 1 : 0, sp.value, sp.has_range ? 1 : 0, sp.min, sp.max);
    jstr(sp.unit);
    printf(",\"label\":");
    jstr(sp.label);
    printf(",\"points\":[");
    for (unsigned i = 0; i < sp.n_points; i++) {
        printf("%s%.17g", i ? "," : "", sp.points[i]);
    }
    printf("],\"n_points\":%u,\"caption\":", (unsigned)sp.n_points);
    jstr(sp.caption);
    printf("}\n");
    return 0;
}

int main(int argc, char **argv)
{
    if (argc >= 2 && strcmp(argv[1], "arb") == 0) {
        return run_arb();
    }
    if (argc >= 2 && strcmp(argv[1], "pwr") == 0) {
        return run_pwr();
    }
    if (argc >= 3 && strcmp(argv[1], "spec") == 0) {
        return run_spec(argv[2]);
    }
    if (argc >= 3 && (strcmp(argv[1], "num") == 0 || strcmp(argv[1], "axis") == 0)) {
        char out[32];
        const double v = strtod(argv[2], NULL);
        if (argv[1][0] == 'n') {
            (void)ma_screen_fmt_number(v, out, sizeof(out));
        } else {
            (void)ma_screen_fmt_axis(v, out, sizeof(out));
        }
        printf("%s\n", out);
        return 0;
    }
    return 2;
}
