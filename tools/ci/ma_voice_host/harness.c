/*
 * Host harness for components/ma_voice (ma_voice_core), driven by tools/ci/test_ma_voice_host.py.
 *
 *   harness run SCRIPT                replays SCRIPT (one input per line) on the fake clock
 *   harness route SPEECH TYPE CODE    prints the ma_router_route result (0 speak, 1 handoff)
 *
 * Script lines (NOW is the fake clock in ms):
 *   link 0|1 NOW            press NOW              tick NOW
 *   tone_done LISTEN|END|ERROR NOW
 *   frame NOW LEVEL [N]     one frame of N samples (default 320) at a constant amplitude LEVEL
 *   turn N                  the NEXT event line carries turn_id N instead of the current one
 *   event KIND NOW [args]   RUN_STARTED run handler | VAD_END | STT_TEXT text | RUN_END | RUN_ERROR code |
 *                           CONV_RESULT type code speech | TTS_URL url | PLAYBACK_STARTED | PLAYBACK_DONE |
 *                           PLAYBACK_FAILED | BUSY      (type and code: "-" means none; the free text is
 *                           the rest of the line after one space, kept as is)
 *
 * Output: one line per action "A t=<now> turn=<n> KIND ...", one MALAT line per finished turn, and at
 * the end "CNT presses=.. turns=.. opens=.. frames=.. stale=.. cancels=.. lost=.." and the MAPRIV line.
 * Test data only.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ma_router.h"
#include "ma_voice_core.h"

static ma_voice_core_t g_core;

static const char *tone_name(ma_tone_id_t t)
{
    return t == MA_TONE_LISTEN ? "LISTEN" : t == MA_TONE_END ? "END" : "ERROR";
}

static const char *state_name(ma_voice_turn_state_t s)
{
    static const char *const n[] = {"idle", "tone_in", "listening", "ending", "thinking", "speaking"};
    return n[s];
}

static const char *err_name(ma_voice_error_t e)
{
    static const char *const n[] = {"none",     "nothing_heard",      "ha_unreachable", "too_long",
                                    "pipeline", "reply_audio_failed", "busy"};
    return n[e];
}

static void print_view(const ma_voice_view_t *v)
{
    printf("VIEW state=%s muted=%d link=%d err=%s blink=%d clear=%d req=\"%s\" resp=\"%s\"", state_name(v->turn_state),
           v->muted, v->link_up, err_name(v->error), v->blink_mic_icon, v->clear_caption, v->request_text,
           v->response_text);
}

static void drain(uint32_t now)
{
    ma_voice_action_t a[MA_VOICE_ACTIONS_MAX];
    size_t n = ma_voice_core_take_actions(&g_core, a, MA_VOICE_ACTIONS_MAX);
    for (size_t i = 0; i < n; i++) {
        printf("A t=%lu turn=%lu ", (unsigned long)now, (unsigned long)a[i].turn_id);
        switch (a[i].kind) {
        case MA_VOICE_ACT_PLAY_TONE: printf("PLAY_TONE %s", tone_name(a[i].tone)); break;
        case MA_VOICE_ACT_OPEN_CAPTURE: printf("OPEN_CAPTURE"); break;
        case MA_VOICE_ACT_CLOSE_CAPTURE: printf("CLOSE_CAPTURE"); break;
        case MA_VOICE_ACT_SEND_RUN_STT: printf("SEND_RUN_STT"); break;
        case MA_VOICE_ACT_SEND_END_OF_AUDIO: printf("SEND_END_OF_AUDIO"); break;
        case MA_VOICE_ACT_SEND_CONVERSATION: printf("SEND_CONVERSATION \"%s\"", a[i].text); break;
        case MA_VOICE_ACT_SEND_RUN_TTS: printf("SEND_RUN_TTS \"%s\"", a[i].text); break;
        case MA_VOICE_ACT_SEND_UNSUBSCRIBE: printf("SEND_UNSUBSCRIBE run=%lu", (unsigned long)a[i].run_id); break;
        case MA_VOICE_ACT_PLAY_URL: printf("PLAY_URL %s", a[i].url); break;
        case MA_VOICE_ACT_STOP_PLAYBACK: printf("STOP_PLAYBACK"); break;
        case MA_VOICE_ACT_VIEW: print_view(&a[i].view); break;
        }
        printf("\n");
    }
    ma_voice_malat_t m;
    char line[256];
    while (ma_voice_core_take_malat(&g_core, &m)) {
        if (ma_voice_format_malat(&m, line, sizeof line) > 0) {
            printf("%s\n", line);
        }
    }
}

static ma_tone_id_t parse_tone(const char *s)
{
    return strcmp(s, "LISTEN") == 0 ? MA_TONE_LISTEN : strcmp(s, "END") == 0 ? MA_TONE_END : MA_TONE_ERROR;
}

static const char *dash_null(const char *s)
{
    return strcmp(s, "-") == 0 ? NULL : s;
}

/* Skip one whitespace-delimited token in *p (NUL-terminates it) and return it. */
static char *token(char **p)
{
    char *s = *p;
    while (*s == ' ') {
        s++;
    }
    char *start = s;
    while (*s != '\0' && *s != ' ') {
        s++;
    }
    if (*s == ' ') {
        *s++ = '\0';
    }
    *p = s;
    return start;
}

static void do_event(char *rest, int64_t turn_override)
{
    ma_voice_evt_t e;
    memset(&e, 0, sizeof e);
    e.turn_id = turn_override >= 0 ? (uint32_t)turn_override : ma_voice_core_turn_id(&g_core);
    char *kind = token(&rest);
    uint32_t now = (uint32_t)strtoul(token(&rest), NULL, 10);
    if (strcmp(kind, "RUN_STARTED") == 0) {
        e.kind = MA_VOICE_EVT_RUN_STARTED;
        e.run_id = (uint32_t)strtoul(token(&rest), NULL, 10);
        e.handler_id = (uint32_t)strtoul(token(&rest), NULL, 10);
    } else if (strcmp(kind, "VAD_END") == 0) {
        e.kind = MA_VOICE_EVT_VAD_END;
    } else if (strcmp(kind, "STT_TEXT") == 0) {
        e.kind = MA_VOICE_EVT_STT_TEXT;
        e.text = rest;
    } else if (strcmp(kind, "RUN_END") == 0) {
        e.kind = MA_VOICE_EVT_RUN_END;
    } else if (strcmp(kind, "RUN_ERROR") == 0) {
        e.kind = MA_VOICE_EVT_RUN_ERROR;
        e.code = dash_null(token(&rest));
    } else if (strcmp(kind, "CONV_RESULT") == 0) {
        e.kind = MA_VOICE_EVT_CONV_RESULT;
        e.response_type = dash_null(token(&rest));
        e.code = dash_null(token(&rest));
        e.speech = rest;
    } else if (strcmp(kind, "TTS_URL") == 0) {
        e.kind = MA_VOICE_EVT_TTS_URL;
        e.url = rest;
    } else if (strcmp(kind, "PLAYBACK_STARTED") == 0) {
        e.kind = MA_VOICE_EVT_PLAYBACK_STARTED;
    } else if (strcmp(kind, "PLAYBACK_DONE") == 0) {
        e.kind = MA_VOICE_EVT_PLAYBACK_DONE;
    } else if (strcmp(kind, "PLAYBACK_FAILED") == 0) {
        e.kind = MA_VOICE_EVT_PLAYBACK_FAILED;
    } else if (strcmp(kind, "BUSY") == 0) {
        e.kind = MA_VOICE_EVT_BUSY;
    } else {
        fprintf(stderr, "unknown event %s\n", kind);
        exit(2);
    }
    ma_voice_core_event(&g_core, &e, now);
    drain(now);
}

static int run_script(const char *path)
{
    FILE *f = fopen(path, "r");
    if (f == NULL) {
        return 2;
    }
    char line[2300];
    int64_t turn_override = -1;
    ma_voice_core_init(&g_core, NULL);
    while (fgets(line, sizeof line, f) != NULL) {
        size_t len = strlen(line);
        while (len > 0 && (line[len - 1] == '\n' || line[len - 1] == '\r')) {
            line[--len] = '\0';
        }
        if (len == 0 || line[0] == '#') {
            continue;
        }
        char *rest = line;
        char *cmd = token(&rest);
        if (strcmp(cmd, "event") == 0) {
            do_event(rest, turn_override);
            turn_override = -1;
        } else if (strcmp(cmd, "turn") == 0) {
            turn_override = (int64_t)strtol(token(&rest), NULL, 10);
        } else if (strcmp(cmd, "link") == 0) {
            int up = atoi(token(&rest));
            uint32_t now = (uint32_t)strtoul(token(&rest), NULL, 10);
            ma_voice_core_set_link(&g_core, up != 0, now);
            drain(now);
        } else if (strcmp(cmd, "press") == 0) {
            uint32_t now = (uint32_t)strtoul(token(&rest), NULL, 10);
            ma_voice_core_press(&g_core, now);
            drain(now);
        } else if (strcmp(cmd, "tick") == 0) {
            uint32_t now = (uint32_t)strtoul(token(&rest), NULL, 10);
            ma_voice_core_tick(&g_core, now);
            drain(now);
        } else if (strcmp(cmd, "tone_done") == 0) {
            ma_tone_id_t t = parse_tone(token(&rest));
            uint32_t now = (uint32_t)strtoul(token(&rest), NULL, 10);
            ma_voice_core_tone_done(&g_core, t, now);
            drain(now);
        } else if (strcmp(cmd, "frame") == 0) {
            uint32_t now = (uint32_t)strtoul(token(&rest), NULL, 10);
            int level = atoi(token(&rest));
            char *ns = token(&rest);
            size_t n = *ns != '\0' ? (size_t)strtoul(ns, NULL, 10) : 320;
            static int16_t pcm[4096];
            if (n > 4096) {
                n = 4096;
            }
            for (size_t i = 0; i < n; i++) {
                pcm[i] = (int16_t)((i & 1) ? -level : level);
            }
            int fwd = ma_voice_core_frame(&g_core, pcm, n, now) ? 1 : 0;
            printf("F t=%lu fwd=%d\n", (unsigned long)now, fwd);
            drain(now);
        } else {
            fprintf(stderr, "unknown command %s\n", cmd);
            return 2;
        }
    }
    fclose(f);
    const ma_voice_counters_t *k = ma_voice_core_counters(&g_core);
    printf("CNT presses=%lu turns=%lu opens=%lu frames=%lu stale=%lu cancels=%lu lost=%lu\n",
           (unsigned long)k->presses, (unsigned long)k->turns_started, (unsigned long)k->subscriber_opens,
           (unsigned long)k->frames_forwarded, (unsigned long)k->stale_events_dropped, (unsigned long)k->cancels,
           (unsigned long)g_core.actions_lost);
    char line2[160];
    if (ma_voice_format_mapriv(k, 300, line2, sizeof line2) > 0) {
        printf("%s\n", line2);
    }
    return 0;
}

int main(int argc, char **argv)
{
    if (argc >= 5 && strcmp(argv[1], "route") == 0) {
        ma_router_input_t in = {.speech = argv[2], .response_type = argv[3], .code = argv[4]};
        printf("%d\n", (int)ma_router_route(&in));
        return 0;
    }
    if (argc >= 3 && strcmp(argv[1], "run") == 0) {
        return run_script(argv[2]);
    }
    return 2;
}
