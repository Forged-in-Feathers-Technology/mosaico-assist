/* Host harness for components/ma_face/ma_face_model.c. Driven by tools/ci/test_ma_face_host.py.
 *
 *   harness sanitize CAP     stdin: raw bytes; stdout: "LEN HEX" (HEX = the output bytes, hex)
 *   harness resolve L T M E U N   link turn muted error_id error_until_ms now_ms; stdout: state
 *   harness touch|touchface  stdin lines "D x y t strip" or "U t strip"; stdout: one event name per line
 *   harness copy ID          stdout: the error copy, or "(null)"
 *   harness link CONN CONF AP EVER HA   Wi-Fi flags and the HA link value; stdout: "EFFECTIVE LINE|(null)"
 *   harness prov SSID IP     stdout: the two provisioning lines, one per row (SSID/IP read as raw bytes
 *                            from stdin, SSID first line, IP second line)
 *   harness view             stdin lines "M id turn clear blink REQUEST|RESPONSE" or "C" (consume the
 *                            one-shot flags); stdout per M: "ACCEPT|DROP id clear blink REQUEST|RESPONSE"
 *                            as held after the merge
 *   harness viewx            stdin lines "M id answerer handoff count" then a TAB and kind_a, name_a,
 *                            outcome_a, kind_b, name_b, outcome_b separated by TABs; stdout per M:
 *                            "ACCEPT|DROP id answerer handoff count" and the six fields, TAB separated
 *   harness resolve L T M E U N [H [R]]   H is the handoff flag, R the ringing flag (default 0)
 *   harness layout KIND SLOTS         stdout: req_y req_h badge(0|1) badge_y slots a_y b_y resp_y resp_h line_y
 *   harness toolline KIND             stdin: name line, outcome line; stdout: the composed line (raw bytes)
 *   harness overflow TOTAL | slots TOTAL | badge ANSWERER   stdout: the text, count or "(null)"
 *   harness maperr|mapans|maptool N   the ma_voice_map result for a voice value
 *   harness homie STATE ANSWERER      1 or 0: ma_face_homie_wanted_for
 *   harness homie_geom full|mark      one line: "box W H" then "chimney|body|eye_l|eye_r|mouth X Y W H R"
 *                                     per part and "roof X1 Y1 X2 Y2 X3 Y3 W"
 *   harness chip N name:remaining:due ...   the chip text for N tracked timers (name may be empty)
 *   harness px FONT TEXT   width in px (ma_face_text_px)
 *   harness consenthit X Y           "HIT allow|deny|none" (ma_face_consent_hit)
 *   harness card NAME K | ring RINGING GENERIC NAME | dot OPEN | doty MINUTES | clock SECONDS
 *   harness prompt                    stdin lines "M id kind" then a TAB and "request|prompt_text"; stdout per M:
 *                                     "ACCEPT|DROP id kind LAYOUT|- LABEL|- show_text" then a TAB and the held prompt_text
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ma_face_model.h"
#include "ma_voice_map.h"

static const char *evt_name(ma_touch_evt_t e)
{
    switch (e) {
    case MA_TOUCH_NONE: return "NONE";
    case MA_TOUCH_TAP: return "TAP";
    case MA_TOUCH_SWIPE_UP: return "SWIPE_UP";
    case MA_TOUCH_STRIP_TOUCH: return "STRIP_TOUCH";
    case MA_TOUCH_STRIP_SWIPE_DOWN: return "STRIP_SWIPE_DOWN";
    case MA_TOUCH_HIDE_STRIP: return "HIDE_STRIP";
    }
    return "?";
}

int main(int argc, char **argv)
{
    if (argc < 2) {
        return 2;
    }
    if (strcmp(argv[1], "sanitize") == 0 && argc == 3) {
        size_t cap = (size_t)strtoul(argv[2], NULL, 10);
        char in[4096];
        size_t n = fread(in, 1, sizeof(in) - 1, stdin);
        in[n] = '\0';
        /* guard bytes after the buffer prove the function never writes past cap */
        char *out = malloc(cap + 8);
        memset(out, 0x5A, cap + 8);
        size_t len = ma_face_sanitize(in, out, cap);
        for (size_t i = cap; i < cap + 8; i++) {
            if ((unsigned char)out[i] != 0x5A) {
                fprintf(stderr, "wrote past cap\n");
                return 3;
            }
        }
        printf("%zu ", len);
        for (size_t i = 0; cap > 0 && i < len; i++) {
            printf("%02x", (unsigned char)out[i]);
        }
        if (cap > 0 && out[len] != '\0') {
            fprintf(stderr, "no NUL\n");
            return 4;
        }
        printf("\n");
        free(out);
        return 0;
    }
    if (strcmp(argv[1], "resolve") == 0 && (argc >= 8 && argc <= 10)) {
        ma_face_inputs_t in = {
            .link = (ma_link_t)atoi(argv[2]),
            .turn = (ma_face_turn_t)atoi(argv[3]),
            .muted = atoi(argv[4]) != 0,
            .error_id = atoi(argv[5]),
            .error_until_ms = (uint32_t)strtoul(argv[6], NULL, 10),
            .now_ms = (uint32_t)strtoul(argv[7], NULL, 10),
            .handoff = argc >= 9 && atoi(argv[8]) != 0,
            .ringing = argc == 10 && atoi(argv[9]) != 0,
        };
        printf("%d\n", (int)ma_face_resolve(&in));
        return 0;
    }
    if (strcmp(argv[1], "touch") == 0 || strcmp(argv[1], "touchface") == 0) {
        const bool face = strcmp(argv[1], "touchface") == 0;
        ma_touch_rec_t rec;
        ma_touch_rec_init(&rec);
        char line[128];
        while (fgets(line, sizeof(line), stdin)) {
            int x, y, strip;
            unsigned long t;
            if (line[0] == 'D' && sscanf(line + 1, "%d %d %lu %d", &x, &y, &t, &strip) == 4) {
                puts(evt_name((face ? ma_touch_rec_feed_face : ma_touch_rec_feed)(&rec, true, (int16_t)x, (int16_t)y, (uint32_t)t, strip != 0)));
            } else if (line[0] == 'U' && sscanf(line + 1, "%lu %d", &t, &strip) == 2) {
                /* release coordinates are deliberately wild: they must be ignored */
                puts(evt_name((face ? ma_touch_rec_feed_face : ma_touch_rec_feed)(&rec, false, 0, 0, (uint32_t)t, strip != 0)));
            } else {
                return 5;
            }
        }
        return 0;
    }
    if (strcmp(argv[1], "copy") == 0 && argc == 3) {
        const char *c = ma_face_error_copy(atoi(argv[2]));
        puts(c ? c : "(null)");
        return 0;
    }
    if (strcmp(argv[1], "view") == 0) {
        static ma_face_view_t latest, in;
        ma_face_view_init(&latest);
        char line[8192];
        while (fgets(line, sizeof(line), stdin)) {
            line[strcspn(line, "\n")] = '\0';
            if (line[0] == 'C') {
                latest.clear_caption = false;
                latest.blink_mic_icon = false;
                continue;
            }
            unsigned long id;
            int turn, clear, blink, used = 0;
            if (line[0] != 'M' ||
                sscanf(line + 1, "%lu %d %d %d %n", &id, &turn, &clear, &blink, &used) < 4) {
                return 5;
            }
            char *req = line + 1 + used;
            char *bar = strchr(req, '|');
            if (bar == NULL) {
                return 5;
            }
            *bar = '\0';
            memset(&in, 0, sizeof(in));
            in.turn_id = (uint32_t)id;
            in.turn = (ma_face_turn_t)turn;
            in.clear_caption = clear != 0;
            in.blink_mic_icon = blink != 0;
            strncpy(in.request_text, req, sizeof(in.request_text) - 1);
            strncpy(in.response_text, bar + 1, sizeof(in.response_text) - 1);
            bool ok = ma_face_view_merge(&latest, &in);
            printf("%s %lu %d %d %s|%s\n", ok ? "ACCEPT" : "DROP", (unsigned long)latest.turn_id,
                   latest.clear_caption, latest.blink_mic_icon, latest.request_text,
                   latest.response_text);
        }
        return 0;
    }
    if (strcmp(argv[1], "maperr") == 0 && argc == 3) {
        printf("%d\n", ma_voice_map_error(atoi(argv[2])));
        return 0;
    }
    if (strcmp(argv[1], "mapans") == 0 && argc == 3) {
        printf("%d\n", ma_voice_map_answerer(atoi(argv[2])));
        return 0;
    }
    if (strcmp(argv[1], "maptool") == 0 && argc == 3) {
        printf("%d\n", ma_voice_map_tool_kind(atoi(argv[2])));
        return 0;
    }
    if (strcmp(argv[1], "badge") == 0 && argc == 3) {
        const char *b = ma_face_badge_text(atoi(argv[2]));
        puts(b ? b : "(null)");
        return 0;
    }
    if (strcmp(argv[1], "slots") == 0 && argc == 3) {
        printf("%u\n", ma_face_tool_slots((unsigned)strtoul(argv[2], NULL, 10)));
        return 0;
    }
    if (strcmp(argv[1], "overflow") == 0 && argc == 3) {
        char out[32];
        size_t n = ma_face_tool_overflow((unsigned)strtoul(argv[2], NULL, 10), out, sizeof(out));
        printf("%zu %s\n", n, out);
        return 0;
    }
    if (strcmp(argv[1], "layout") == 0 && argc == 4) {
        ma_face_layout_t l;
        ma_face_layout((ma_face_layout_kind_t)atoi(argv[2]), (unsigned)strtoul(argv[3], NULL, 10), &l);
        printf("%d %d %d %d %u %d %d %d %d %d\n", l.req_y, l.req_h, l.has_badge, l.badge_y,
               l.tool_slots, l.tool_a_y, l.tool_b_y, l.resp_y, l.resp_h, l.line_y);
        return 0;
    }
    if (strcmp(argv[1], "toolline") == 0 && argc == 3) {
        char name[512] = "", outcome[512] = "";
        if (fgets(name, sizeof(name), stdin) == NULL) {
            return 5;
        }
        if (fgets(outcome, sizeof(outcome), stdin) == NULL) {
            outcome[0] = '\0';
        }
        name[strcspn(name, "\n")] = '\0';
        outcome[strcspn(outcome, "\n")] = '\0';
        char out[80];
        memset(out, 0x5A, sizeof(out));
        size_t n = ma_face_tool_line(atoi(argv[2]), name, outcome, out, 48);
        if (out[n] != '\0' || (unsigned char)out[48] != 0x5A) {
            fprintf(stderr, "bad termination or overrun\n");
            return 4;
        }
        printf("%s\n", out);
        return 0;
    }
    if (strcmp(argv[1], "viewx") == 0) {
        static ma_face_view_t latest, in;
        ma_face_view_init(&latest);
        char line[4096];
        while (fgets(line, sizeof(line), stdin)) {
            line[strcspn(line, "\n")] = '\0';
            unsigned long id;
            int answerer, handoff, count, used = 0;
            if (line[0] != 'M' ||
                sscanf(line + 1, "%lu %d %d %d%n", &id, &answerer, &handoff, &count, &used) < 4) {
                return 5;
            }
            char *f[6] = {0};
            char *cur = line + 1 + used;
            cur = (*cur == '\t') ? cur + 1 : NULL;
            for (int i = 0; i < 6 && cur != NULL; i++) {
                f[i] = cur;
                char *tab = strchr(cur, '\t');
                if (tab != NULL) {
                    *tab = '\0';
                    cur = tab + 1;
                } else {
                    cur = NULL;
                }
            }
            memset(&in, 0, sizeof(in));
            in.turn_id = (uint32_t)id;
            in.answerer = answerer;
            in.handoff = handoff != 0;
            in.tool_count = (uint8_t)count;
            in.tool_a_kind = f[0] ? atoi(f[0]) : 0;
            if (f[1]) strncpy(in.tool_a_name, f[1], sizeof(in.tool_a_name) - 1);
            if (f[2]) strncpy(in.tool_a_outcome, f[2], sizeof(in.tool_a_outcome) - 1);
            in.tool_b_kind = f[3] ? atoi(f[3]) : 0;
            if (f[4]) strncpy(in.tool_b_name, f[4], sizeof(in.tool_b_name) - 1);
            if (f[5]) strncpy(in.tool_b_outcome, f[5], sizeof(in.tool_b_outcome) - 1);
            bool ok = ma_face_view_merge(&latest, &in);
            printf("%s %lu %d %d %u\t%d\t%s\t%s\t%d\t%s\t%s\n", ok ? "ACCEPT" : "DROP",
                   (unsigned long)latest.turn_id, latest.answerer, latest.handoff, latest.tool_count,
                   latest.tool_a_kind, latest.tool_a_name, latest.tool_a_outcome,
                   latest.tool_b_kind, latest.tool_b_name, latest.tool_b_outcome);
        }
        return 0;
    }
    if (strcmp(argv[1], "homie") == 0 && argc == 4) {
        printf("%d\n", ma_face_homie_wanted_for(atoi(argv[3]), (ma_face_state_t)atoi(argv[2])) ? 1 : 0);
        return 0;
    }
    if (strcmp(argv[1], "homie_geom") == 0 && argc == 3) {
        ma_face_homie_geom_t g;
        memset(&g, 0x7F, sizeof(g));
        ma_face_homie_geom(strcmp(argv[2], "mark") == 0 ? MA_FACE_HOMIE_GEOM_MARK : MA_FACE_HOMIE_GEOM_FULL, &g);
        printf("box %d %d\n", g.box_w, g.box_h);
        const struct { const char *n; const ma_face_hpart_t *p; } parts[] = {
            {"chimney", &g.chimney}, {"body", &g.body}, {"eye_l", &g.eye_l},
            {"eye_r", &g.eye_r}, {"mouth", &g.mouth},
        };
        for (size_t i = 0; i < sizeof(parts) / sizeof(parts[0]); i++) {
            printf("%s %d %d %d %d %d\n", parts[i].n, parts[i].p->x, parts[i].p->y, parts[i].p->w,
                   parts[i].p->h, parts[i].p->r);
        }
        printf("roof %d %d %d %d %d %d %d\n", g.roof[0][0], g.roof[0][1], g.roof[1][0], g.roof[1][1],
               g.roof[2][0], g.roof[2][1], g.roof_w);
        return 0;
    }
    if (strcmp(argv[1], "prompt") == 0) {
        static ma_face_view_t latest, in;
        ma_face_view_init(&latest);
        char line[4096];
        while (fgets(line, sizeof(line), stdin)) {
            line[strcspn(line, "\n")] = '\0';
            unsigned long id;
            int kind, used = 0;
            if (line[0] != 'M' || sscanf(line + 1, "%lu %d%n", &id, &kind, &used) < 2) {
                return 5;
            }
            char *tab = line + 1 + used;
            char *bar = (*tab == '\t') ? strchr(tab + 1, '|') : NULL;
            if (bar == NULL) {
                return 5;
            }
            *bar = '\0';
            memset(&in, 0, sizeof(in));
            in.turn_id = (uint32_t)id;
            in.prompt_kind = kind;
            strncpy(in.request_text, tab + 1, sizeof(in.request_text) - 1);
            strncpy(in.prompt_text, bar + 1, sizeof(in.prompt_text) - 1);
            bool ok = ma_face_view_merge(&latest, &in);
            ma_face_prompt_layout_t pl;
            bool sel = ma_face_prompt_layout(&latest, &pl);
            char lay[8];
            snprintf(lay, sizeof(lay), "%d", sel ? (int)pl.kind : -1);
            printf("%s %lu %d %s %s %d\t%s\n", ok ? "ACCEPT" : "DROP", (unsigned long)latest.turn_id,
                   latest.prompt_kind, sel ? lay : "-", sel && pl.label ? pl.label : "-",
                   sel && pl.show_text, latest.prompt_text);
        }
        return 0;
    }
    if (strcmp(argv[1], "chip") == 0 && argc >= 3) {
        ma_face_timers_t t;
        memset(&t, 0, sizeof(t));
        t.n = (uint8_t)atoi(argv[2]);
        for (int i = 0; i < 3 && 3 + i < argc; i++) {
            char *arg = argv[3 + i];
            char *c2 = strrchr(arg, ':');
            if (c2 == NULL) {
                return 5;
            }
            *c2 = '\0';
            char *c1 = strrchr(arg, ':');
            if (c1 == NULL) {
                return 5;
            }
            *c1 = '\0';
            strncpy(t.e[i].name, arg, sizeof(t.e[i].name) - 1);
            t.e[i].remaining_s = (uint32_t)strtoul(c1 + 1, NULL, 10);
            t.e[i].due = atoi(c2 + 1) != 0;
        }
        char out[96];
        memset(out, 0x5A, sizeof(out));
        size_t n = ma_face_chip_text(&t, out, 64);
        if (out[n] != '\0' || (unsigned char)out[64] != 0x5A) {
            return 4;
        }
        printf("%s\n", out);
        return 0;
    }
    if (strcmp(argv[1], "card") == 0 && argc == 4) {
        char out[96];
        memset(out, 0x5A, sizeof(out));
        size_t n = ma_face_card_name(argv[2], (unsigned)atoi(argv[3]), out, 64);
        if (out[n] != '\0' || (unsigned char)out[64] != 0x5A) {
            return 4;
        }
        printf("%s\n", out);
        return 0;
    }
    if (strcmp(argv[1], "ring") == 0 && argc == 5) {
        ma_face_timers_t t;
        memset(&t, 0, sizeof(t));
        t.ringing = (uint8_t)atoi(argv[2]);
        t.ring_generic = atoi(argv[3]) != 0;
        strncpy(t.ring_name, argv[4], sizeof(t.ring_name) - 1);
        char l1[96], l3[96];
        ma_face_ring_lines(&t, l1, 64, l3, 64);
        printf("%s\n%s\n", l1, l3);
        return 0;
    }
    if (strcmp(argv[1], "dot") == 0 && argc == 3) {
        printf("%d\n", ma_face_dot_visible(atoi(argv[2]) != 0) ? 1 : 0);
        return 0;
    }
    if (strcmp(argv[1], "doty") == 0 && argc == 3) {
        printf("%d\n", (int)ma_face_dot_y((uint32_t)strtoul(argv[2], NULL, 10)));
        return 0;
    }
    if (strcmp(argv[1], "consenthit") == 0 && argc == 4) {
        const ma_face_consent_hit_t h = ma_face_consent_hit(atoi(argv[2]), atoi(argv[3]));
        printf("HIT %s\n", h == MA_FACE_CONSENT_HIT_ALLOW ? "allow" : h == MA_FACE_CONSENT_HIT_DENY ? "deny" : "none");
        return 0;
    }
    if (strcmp(argv[1], "clock") == 0 && argc == 3) {
        char out[32];
        size_t n = ma_face_fmt_clock((uint32_t)strtoul(argv[2], NULL, 10), out, sizeof(out));
        printf("%s\n", out);
        return n == strlen(out) ? 0 : 4;
    }
    if (strcmp(argv[1], "px") == 0 && argc == 4) {
        printf("%u\n", ma_face_text_px(atoi(argv[2]), argv[3]));
        return 0;
    }
    if (strcmp(argv[1], "link") == 0 && argc == 7) {
        ma_face_net_t net = {
            .sta_connected = atoi(argv[2]) != 0,
            .sta_configured = atoi(argv[3]) != 0,
            .ap_active = atoi(argv[4]) != 0,
            .ever_connected = atoi(argv[5]) != 0,
        };
        ma_link_t eff = ma_face_effective_link(&net, (ma_link_t)atoi(argv[6]));
        const char *c = ma_face_link_copy(eff, net.ever_connected);
        printf("%d %s\n", (int)eff, c ? c : "(null)");
        return 0;
    }
    if (strcmp(argv[1], "prov") == 0) {
        char ssid[256] = "", ip[256] = "";
        if (fgets(ssid, sizeof(ssid), stdin) == NULL || fgets(ip, sizeof(ip), stdin) == NULL) {
            return 5;
        }
        ssid[strcspn(ssid, "\n")] = '\0';
        ip[strcspn(ip, "\n")] = '\0';
        char l1[96], l2[96];
        ma_face_provision_lines(ssid, ip, l1, sizeof(l1), l2, sizeof(l2));
        printf("%s\n%s\n", l1, l2);
        return 0;
    }
    return 2;
}
