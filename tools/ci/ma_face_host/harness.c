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
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ma_face_model.h"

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
    if (strcmp(argv[1], "resolve") == 0 && argc == 8) {
        ma_face_inputs_t in = {
            .link = (ma_link_t)atoi(argv[2]),
            .turn = (ma_face_turn_t)atoi(argv[3]),
            .muted = atoi(argv[4]) != 0,
            .error_id = atoi(argv[5]),
            .error_until_ms = (uint32_t)strtoul(argv[6], NULL, 10),
            .now_ms = (uint32_t)strtoul(argv[7], NULL, 10),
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
