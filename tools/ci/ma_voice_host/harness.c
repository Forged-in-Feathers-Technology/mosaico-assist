/*
 * Host harness for components/ma_voice (ma_voice_core), driven by tools/ci/test_ma_voice_host.py.
 *
 *   harness run SCRIPT                replays SCRIPT (one input per line) on the fake clock
 *   harness route SPEECH TYPE CODE [BRAIN HA_AGENT AUTO_AGENT READY [FIRST_AGENT]]
 *                                     prints the ma_router_route route: 0 speak HA, 1 handoff to ESP-Claw,
 *                                     2 handoff to a HA AI agent, 3 fail (BRAIN auto|claw|ha|off, "-" no agent;
 *                                     default: claw, ready)
 *   harness trim CAP TEXT [OUTSIZE]  prints ma_reply_trim(TEXT, CAP) into a buffer of OUTSIZE (default 1100) bytes
 *   harness fuzz SEED COUNT PRESSES   COUNT seeded pseudo-random inputs (PRESSES 0: never a press, 1: presses
 *                                     allowed); prints a FUZZ line with the counters and the violations found
 *
 * Script lines (NOW is the fake clock in ms):
 *   link 0|1 NOW            press NOW              tick NOW          tap NOW          mute 0|1 NOW
 *   cfg KEY VALUE           (before the first input) eos_mode quick|default, quick_rms, quick_speech_frames,
 *                           quick_hangover_ms, listen_cap_ms, reply_timeout_ms, run_start_timeout_ms, guard_ms,
 *                           fallback_timeout_ms, reply_cap_bytes, followup_window_ms
 *   brain MODE HA_AGENT AUTO_AGENT READY [FIRST_AGENT]   auto|claw|ha|off, "-" for no agent id, 1 when
 *                           ESP-Claw is ready, FIRST_AGENT the first agent HA lists (default none);
 *                           applies from the next press (the default is off)
 *   frames NOW COUNT LEVEL  COUNT frames of 320 samples at LEVEL, 20 ms apart from NOW; prints one FR line
 *   ask NOW TEXT            a Home Assistant question (ma_voice_core_ha_ask); prints "ASK 0|1" (1 when accepted)
 *   inturn                  prints "INTURN 0|1" (ma_voice_core_in_turn)
 *   tone_done LISTEN|END|ERROR NOW
 *   frame NOW LEVEL [N]     one frame of N samples (default 320) at a constant amplitude LEVEL
 *   turn N                  the NEXT event line carries turn_id N instead of the current one
 *   event KIND NOW [args]   RUN_STARTED run handler | VAD_END | STT_TEXT text | RUN_END | RUN_ERROR code |
 *                           CONV_RESULT type code speech | TTS_URL url | PLAYBACK_STARTED | PLAYBACK_DONE |
 *                           PLAYBACK_FAILED | BUSY      (type and code: "-" means none; the free text is
 *                           the rest of the line after one space, kept as is)
 *                           CONV_JSON FILE (a conversation/process result object parsed by ma_ha_parse_conversation,
 *                           also prints "ROUTE route=<n> fail=<n>") | AGENT_REPLY text |
 *                           AGENT_ERROR key_rejected|unreachable|no_key|other |
 *                           AGENT_TOOL read|control|blocked|failed NAME OUTCOME
 *
 * Output: one line per action "A t=<now> turn=<n> KIND ...", one MALAT line per finished turn, and at
 * the end "CNT presses=.. turns=.. opens=.. frames=.. stale=.. cancels=.. lost=.." and the MAPRIV line.
 * Test data only.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ma_ha_proto.h"
#include "ma_reply.h"
#include "ma_router.h"
#include "ma_voice_core.h"

static ma_voice_core_t g_core;
static ma_voice_core_cfg_t g_cfg;
static int g_inited;
static ma_router_cfg_t g_rcfg = {.brain = MA_BRAIN_OFF};  /* the harness's own copy: for the ROUTE line */
static char g_rha[64], g_rauto[64], g_rfirst[64];
static int g_rcfg_set;

static void ensure_init(void)
{
    if (!g_inited) {
        ma_voice_core_init(&g_core, &g_cfg);
        g_inited = 1;
    }
}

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
    static const char *const n[] = {"none",           "nothing_heard",      "ha_unreachable",
                                    "too_long",       "pipeline_error",     "reply_audio_failed",
                                    "busy",           "no_brain",           "agent_no_key",
                                    "agent_key_rejected", "agent_unreachable", "agent_timeout",
                                    "ha_ai_failed"};
    return n[e];
}

static const char *ans_name(ma_voice_answerer_t a)
{
    static const char *const n[] = {"none", "ha", "ha_ai", "agent"};
    return n[a];
}

static void tool_str(const ma_voice_tool_t *t, uint8_t count, char *out, size_t cap)
{
    static const char *const k[] = {"read", "control", "blocked", "failed"};
    if (count == 0) {
        snprintf(out, cap, "-");
    } else {
        snprintf(out, cap, "%s/%s/%s", k[t->kind], t->name, t->outcome);
    }
}

static void print_view(const ma_voice_view_t *v)
{
    char first[96], last[96];
    tool_str(&v->tool_first, v->tool_count, first, sizeof first);
    tool_str(&v->tool_last, v->tool_count, last, sizeof last);
    printf("VIEW state=%s muted=%d link=%d err=%s blink=%d clear=%d origin=%s prompt=%d ans=%s handoff=%d tools=%u "
           "first=%s last=%s req=\"%s\" resp=\"%s\"",
           state_name(v->turn_state), v->muted, v->link_up, err_name(v->error), v->blink_mic_icon, v->clear_caption,
           v->origin == MA_VOICE_ORIGIN_HA_QUESTION ? "question" : "press",
           v->prompt_kind == MA_VOICE_PROMPT_QUESTION ? 1 : 0, ans_name(v->answerer), v->handoff,
           (unsigned)v->tool_count, first, last, v->request_text, v->response_text);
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
        case MA_VOICE_ACT_SEND_CONVERSATION:
            printf("SEND_CONVERSATION \"%s\" agent=%s conv=%s", a[i].text, a[i].agent_id != NULL ? a[i].agent_id : "(null)",
                   a[i].conversation_id != NULL ? a[i].conversation_id : "(null)");
            break;
        case MA_VOICE_ACT_SEND_RUN_TTS: printf("SEND_RUN_TTS \"%s\"", a[i].text); break;
        case MA_VOICE_ACT_SEND_UNSUBSCRIBE: printf("SEND_UNSUBSCRIBE run=%lu", (unsigned long)a[i].run_id); break;
        case MA_VOICE_ACT_PLAY_URL: printf("PLAY_URL %s", a[i].url); break;
        case MA_VOICE_ACT_STOP_PLAYBACK: printf("STOP_PLAYBACK"); break;
        case MA_VOICE_ACT_VIEW: print_view(&a[i].view); break;
        case MA_VOICE_ACT_HANDOFF_AGENT: printf("HANDOFF_AGENT \"%s\"", a[i].text); break;
        case MA_VOICE_ACT_CANCEL_AGENT: printf("CANCEL_AGENT"); break;
        case MA_VOICE_ACT_SEND_ANSWER: printf("SEND_ANSWER \"%s\"", a[i].text); break;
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

static ma_brain_t parse_brain(const char *s)
{
    return strcmp(s, "claw") == 0 ? MA_BRAIN_CLAW : strcmp(s, "ha") == 0 ? MA_BRAIN_HA : strcmp(s, "off") == 0 ? MA_BRAIN_OFF
                                                                                                           : MA_BRAIN_AUTO;
}

static void set_brain(const char *mode, const char *ha, const char *au, int ready, const char *first)
{
    snprintf(g_rha, sizeof g_rha, "%s", strcmp(ha, "-") == 0 ? "" : ha);
    snprintf(g_rauto, sizeof g_rauto, "%s", strcmp(au, "-") == 0 ? "" : au);
    snprintf(g_rfirst, sizeof g_rfirst, "%s", first == NULL || strcmp(first, "-") == 0 ? "" : first);
    g_rcfg.brain = parse_brain(mode);
    g_rcfg.ha_agent_id = g_rha;
    g_rcfg.auto_agent_id = g_rauto;
    g_rcfg.first_agent_id = g_rfirst;
    g_rcfg.claw_ready = ready != 0;
    g_rcfg_set = 1;
    ma_voice_core_set_brain(&g_core, &g_rcfg);
}

static void do_event(char *rest, int64_t turn_override)
{
    ma_voice_evt_t e;
    ma_conv_result_t cr;
    ma_voice_tool_t tool;
    memset(&e, 0, sizeof e);
    memset(&tool, 0, sizeof tool);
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
    } else if (strcmp(kind, "CONV_JSON") == 0) {
        static char json[8192];
        FILE *jf = fopen(rest, "r");
        if (jf == NULL) {
            fprintf(stderr, "cannot read %s\n", rest);
            exit(2);
        }
        size_t jn = fread(json, 1, sizeof json - 1, jf);
        fclose(jf);
        json[jn] = '\0';
        const int pr = ma_ha_parse_conversation(json, jn, &cr);
        if (pr != 0) {
            fprintf(stderr, "ma_ha_parse_conversation: %d\n", pr);
            exit(2);
        }
        e.kind = MA_VOICE_EVT_CONV_RESULT;
        e.response_type = cr.response_type;
        e.code = cr.code[0] != '\0' ? cr.code : NULL;
        e.speech = cr.speech;
        e.conversation_id = cr.conversation_id;
        ma_router_input_t in = {.speech = e.speech, .response_type = e.response_type, .code = e.code};
        const ma_route_decision_t d = ma_router_route(&in, g_rcfg_set ? &g_rcfg : NULL);
        printf("ROUTE route=%d fail=%d\n", (int)d.route, (int)d.fail);
    } else if (strcmp(kind, "AGENT_REPLY") == 0) {
        e.kind = MA_VOICE_EVT_AGENT_REPLY;
        e.text = rest;
    } else if (strcmp(kind, "AGENT_ERROR") == 0) {
        e.kind = MA_VOICE_EVT_AGENT_ERROR;
        const char *n = token(&rest);
        e.error = strcmp(n, "key_rejected") == 0   ? MA_VOICE_ERR_AGENT_KEY_REJECTED
                  : strcmp(n, "unreachable") == 0 ? MA_VOICE_ERR_AGENT_UNREACHABLE
                  : strcmp(n, "no_key") == 0      ? MA_VOICE_ERR_AGENT_NO_KEY
                                                  : MA_VOICE_ERR_BUSY;  /* "other": must map to unreachable */
    } else if (strcmp(kind, "AGENT_TOOL") == 0) {
        e.kind = MA_VOICE_EVT_AGENT_TOOL;
        const char *k = token(&rest);
        tool.kind = strcmp(k, "control") == 0 ? MA_VOICE_TOOL_CONTROL
                    : strcmp(k, "blocked") == 0 ? MA_VOICE_TOOL_BLOCKED
                    : strcmp(k, "failed") == 0  ? MA_VOICE_TOOL_FAILED
                                                : MA_VOICE_TOOL_READ;
        snprintf(tool.name, sizeof tool.name, "%s", token(&rest));
        snprintf(tool.outcome, sizeof tool.outcome, "%s", token(&rest));
        e.tool = &tool;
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
    ma_voice_core_cfg_default(&g_cfg);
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
        if (strcmp(cmd, "cfg") == 0) {
            char *key = token(&rest);
            char *val = token(&rest);
            const uint32_t n = (uint32_t)strtoul(val, NULL, 10);
            if (strcmp(key, "eos_mode") == 0) {
                g_cfg.eos_mode = strcmp(val, "quick") == 0 ? MA_EOS_QUICK : MA_EOS_DEFAULT;
            } else if (strcmp(key, "quick_rms") == 0) {
                g_cfg.quick_rms_threshold = n;
            } else if (strcmp(key, "quick_speech_frames") == 0) {
                g_cfg.quick_speech_frames = n;
            } else if (strcmp(key, "quick_hangover_ms") == 0) {
                g_cfg.quick_hangover_ms = n;
            } else if (strcmp(key, "listen_cap_ms") == 0) {
                g_cfg.listen_cap_ms = n;
            } else if (strcmp(key, "reply_timeout_ms") == 0) {
                g_cfg.reply_timeout_ms = n;
            } else if (strcmp(key, "run_start_timeout_ms") == 0) {
                g_cfg.run_start_timeout_ms = n;
            } else if (strcmp(key, "guard_ms") == 0) {
                g_cfg.capture_guard_ms = n;
            } else if (strcmp(key, "fallback_timeout_ms") == 0) {
                g_cfg.fallback_timeout_ms = n;
            } else if (strcmp(key, "reply_cap_bytes") == 0) {
                g_cfg.reply_cap_bytes = n;
            } else if (strcmp(key, "followup_window_ms") == 0) {
                g_cfg.followup_window_ms = n;
            } else {
                fprintf(stderr, "unknown cfg %s\n", key);
                return 2;
            }
            continue;
        }
        ensure_init();
        if (strcmp(cmd, "event") == 0) {
            do_event(rest, turn_override);
            turn_override = -1;
        } else if (strcmp(cmd, "brain") == 0) {
            char *mode = token(&rest);
            char *ha = token(&rest);
            char *au = token(&rest);
            const int ready = atoi(token(&rest));
            set_brain(mode, ha, au, ready, token(&rest));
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
        } else if (strcmp(cmd, "ask") == 0) {
            uint32_t now = (uint32_t)strtoul(token(&rest), NULL, 10);
            const bool taken = ma_voice_core_ha_ask(&g_core, rest, now);
            printf("ASK %d\n", taken ? 1 : 0);
            drain(now);
        } else if (strcmp(cmd, "inturn") == 0) {
            printf("INTURN %d\n", ma_voice_core_in_turn(&g_core) ? 1 : 0);
        } else if (strcmp(cmd, "tap") == 0) {
            uint32_t now = (uint32_t)strtoul(token(&rest), NULL, 10);
            ma_voice_core_tap(&g_core, now);
            drain(now);
        } else if (strcmp(cmd, "mute") == 0) {
            int on = atoi(token(&rest));
            uint32_t now = (uint32_t)strtoul(token(&rest), NULL, 10);
            ma_voice_core_set_mute(&g_core, on != 0, now);
            drain(now);
        } else if (strcmp(cmd, "frames") == 0) {
            uint32_t now = (uint32_t)strtoul(token(&rest), NULL, 10);
            int count = atoi(token(&rest));
            int level = atoi(token(&rest));
            static int16_t pcm[320];
            for (size_t i = 0; i < 320; i++) {
                pcm[i] = (int16_t)((i & 1) ? -level : level);
            }
            int fwd = 0;
            for (int k = 0; k < count; k++) {
                const uint32_t t = now + (uint32_t)k * 20u;
                fwd += ma_voice_core_frame(&g_core, pcm, 320, t) ? 1 : 0;
                drain(t);
            }
            printf("FR t=%lu count=%d fwd=%d\n", (unsigned long)now, count, fwd);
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
    ensure_init();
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

static uint32_t g_rng;

static uint32_t rnd(void)
{
    g_rng ^= g_rng << 13;
    g_rng ^= g_rng >> 17;
    g_rng ^= g_rng << 5;
    return g_rng;
}

static int run_fuzz(uint32_t seed, int count, int presses)
{
    static const char *const texts[] = {"turn on the lamp", "turn on the lamp", "turn on the lamp", "caf\xc3\xa9",
                                        "",                 "   ",              "turn on the lamp", "turn on the lamp"};
    static const char *const codes[] = {"stt-no-text-recognized", "other", NULL};
    static int16_t pcm[320];
    g_rng = seed * 2654435761u + 12345u;
    if (g_rng == 0) {
        g_rng = 1;
    }
    ma_voice_core_cfg_default(&g_cfg);
    g_cfg.eos_mode = (seed & 1u) ? MA_EOS_QUICK : MA_EOS_DEFAULT;
    ma_voice_core_init(&g_core, &g_cfg);
    g_inited = 1;
    uint32_t now = 0;
    int violations = 0, speaking = 0, played = 0, opens_seen = 0;
    for (int i = 0; i < count; i++) {
        now += rnd() % 60u;
        const uint32_t r = rnd() % 100u;
        if (r < 18) {
            ma_voice_core_tick(&g_core, now);
        } else if (r < 28) {
            const int level = (int)(rnd() % 3000u);
            for (size_t k = 0; k < 320; k++) {
                pcm[k] = (int16_t)((k & 1) ? -level : level);
            }
            ma_voice_core_frame(&g_core, pcm, 320, now);
        } else if (r < 33) {
            if (ma_voice_core_state(&g_core) == MA_VOICE_IDLE || rnd() % 4u == 0) {
                ma_voice_core_tap(&g_core, now);
            }
        } else if (r < 36) {
            ma_voice_core_set_mute(&g_core, (rnd() & 1u) != 0, now);
        } else if (r < 41) {
            ma_voice_core_set_link(&g_core, (rnd() % 5u) != 0, now);
        } else if (r < 49) {
            ma_voice_core_tone_done(&g_core, (ma_tone_id_t)(rnd() % 3u), now);
        } else if (r < 54) {
            if (presses && (ma_voice_core_state(&g_core) == MA_VOICE_IDLE || rnd() % 4u == 0)) {
                ma_voice_core_press(&g_core, now);
            }
        } else {
            ma_voice_evt_t e;
            memset(&e, 0, sizeof e);
            const uint32_t cur = ma_voice_core_turn_id(&g_core);
            e.turn_id = (rnd() % 4u) == 0 ? cur + rnd() % 3u : cur;
            e.kind = (ma_voice_evt_kind_t)(rnd() % 11u);
            if (rnd() % 10u < 7u) {  /* mostly the event that moves the current state on, so turns get deep */
                e.turn_id = cur;
                switch (ma_voice_core_state(&g_core)) {
                case MA_VOICE_TONE_IN: e.kind = MA_VOICE_EVT_RUN_STARTED; break;
                case MA_VOICE_LISTENING: e.kind = (rnd() & 1u) ? MA_VOICE_EVT_VAD_END : MA_VOICE_EVT_STT_TEXT; break;
                case MA_VOICE_ENDING: e.kind = (rnd() & 1u) ? MA_VOICE_EVT_STT_TEXT : MA_VOICE_EVT_RUN_END; break;
                case MA_VOICE_THINKING: {
                    static const ma_voice_evt_kind_t k[] = {MA_VOICE_EVT_RUN_END, MA_VOICE_EVT_CONV_RESULT,
                                                            MA_VOICE_EVT_TTS_URL, MA_VOICE_EVT_RUN_STARTED};
                    e.kind = k[rnd() % 4u];
                    break;
                }
                case MA_VOICE_SPEAKING:
                    e.kind = (rnd() & 1u) ? MA_VOICE_EVT_PLAYBACK_STARTED : MA_VOICE_EVT_PLAYBACK_DONE;
                    break;
                default: break;
                }
            }
            e.run_id = 1 + rnd() % 9u;
            e.handler_id = 1 + rnd() % 3u;
            e.text = texts[rnd() % 8u];
            e.speech = texts[rnd() % 8u];
            e.url = (rnd() % 8u) ? "/api/tts_proxy/x.mp3" : "";
            e.code = codes[rnd() % 3u];
            e.response_type = "action_done";
            ma_voice_core_event(&g_core, &e, now);
        }
        ma_voice_action_t a[MA_VOICE_ACTIONS_MAX];
        size_t n = ma_voice_core_take_actions(&g_core, a, MA_VOICE_ACTIONS_MAX);
        for (size_t k = 0; k < n; k++) {
            if (a[k].kind == MA_VOICE_ACT_PLAY_URL) {
                speaking = 1;
                played++;
            }
            if (a[k].kind == MA_VOICE_ACT_VIEW && a[k].view.turn_state == MA_VOICE_IDLE) {
                speaking = 0;
            }
            if (a[k].kind == MA_VOICE_ACT_OPEN_CAPTURE) {
                opens_seen++;
                if (!presses || speaking || ma_voice_core_state(&g_core) != MA_VOICE_LISTENING) {
                    violations++;  /* an open without a press, while speaking, or outside a listening turn */
                }
            }
        }
        const ma_voice_counters_t *kc = ma_voice_core_counters(&g_core);
        if (kc->subscriber_opens > kc->turns_started || kc->subscriber_opens != (uint32_t)opens_seen ||
            kc->turns_started > kc->presses) {
            violations++;
        }
        ma_voice_malat_t m;
        while (ma_voice_core_take_malat(&g_core, &m)) {
        }
    }
    const ma_voice_counters_t *k = ma_voice_core_counters(&g_core);
    printf("FUZZ seed=%lu presses=%lu turns=%lu subscriber_opens=%lu frames=%lu stale=%lu cancels=%lu played=%d "
           "lost=%lu violations=%d\n",
           (unsigned long)seed, (unsigned long)k->presses, (unsigned long)k->turns_started,
           (unsigned long)k->subscriber_opens, (unsigned long)k->frames_forwarded,
           (unsigned long)k->stale_events_dropped, (unsigned long)k->cancels, played, (unsigned long)g_core.actions_lost,
           violations + (int)g_core.actions_lost);
    return 0;
}

int main(int argc, char **argv)
{
    if (argc >= 5 && strcmp(argv[1], "fuzz") == 0) {
        return run_fuzz((uint32_t)strtoul(argv[2], NULL, 10), atoi(argv[3]), atoi(argv[4]));
    }
    if (argc >= 5 && strcmp(argv[1], "route") == 0) {
        ma_router_input_t in = {.speech = argv[2], .response_type = argv[3], .code = argv[4]};
        ma_router_cfg_t rc = {.brain = MA_BRAIN_CLAW, .ha_agent_id = "-", .auto_agent_id = "-", .claw_ready = true};
        if (argc >= 9) {
            set_brain(argv[5], argv[6], argv[7], atoi(argv[8]), argc >= 10 ? argv[9] : NULL);
            rc = g_rcfg;
        }
        printf("%d\n", (int)ma_router_route(&in, &rc).route);
        return 0;
    }
    if (argc >= 4 && strcmp(argv[1], "trim") == 0) {
        char out[1100];
        size_t out_size = argc >= 5 ? (size_t)strtoul(argv[4], NULL, 10) : sizeof out;
        if (out_size > sizeof out) {
            out_size = sizeof out;
        }
        const size_t n = ma_reply_trim(argv[3], (size_t)strtoul(argv[2], NULL, 10), out, out_size);
        printf("%zu:%s\n", n, out);
        return 0;
    }
    if (argc >= 3 && strcmp(argv[1], "run") == 0) {
        return run_script(argv[2]);
    }
    return 2;
}
