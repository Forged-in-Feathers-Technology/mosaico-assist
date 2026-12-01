/* Host harness for components/ma_ha_link/ma_ha_link_core.c (the pure persistent-session core),
 * driven by tools/ci/test_ma_ha_link_core_host.py one command per stdin line. Test data only: the
 * core never sees the token, so none appears here.
 *
 *   init SEED NOW
 *   wifi NOW 0|1
 *   cfg NOW 0|1 [PIPELINE]      settings changed: configured flag and stored pipeline id
 *   open NOW | closed NOW | pause NOW | resume NOW | tick NOW
 *   text NOW JSON...
 *   until FROM TO STEP          tick from FROM in STEP ms; stop at the first OPEN
 *   cmd KIND [SUB] [TEXT...]    stt | conv | tts | unsub ; prints id and the built text
 *   cmd convto AGENT CONVID|- TEXT...   conversation to a chosen agent (CONVID - is none)
 *   entities NOW CONTROL|- OCCUPANCY|-   set_entities, then a tick at NOW
 *   satellite NOW NAME MANUAL|-         set_satellite (NAME - is none), then a tick at NOW
 *   occupancy NOW 0|1                   set_occupancy, then a tick at NOW
 *   answer NOW TEXT...                  MA_LINK_CMD_ANSWER: prints "SEND ANSWER <json>" or none
 *   abort ID
 *   bld agents|list ID          the core's own request text built for ID (what the glue sends)
 *   info
 * Each command prints one line of tab-separated outputs ("none" for no output):
 *   open, close, send:auth, send:list:ID, send:agents:ID, status:NAME, deliver:KIND:ID[:EVENT:handler=N],
 *   SEND KIND JSON (entity, template, occupancy and unsubscribe sends, built like the glue builds them),
 *   OUT ENTITY question|control STATE, OUT SATELLITE ID|-
 */
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ma_ha_link_core.h"

static ma_ha_link_core_t g_c;   /* about 8 KB: static, not on the stack */

static const char *status_name(ma_ha_link_status_t s)
{
    switch (s) {
    case MA_LINK_UNCONFIGURED: return "UNCONFIGURED";
    case MA_LINK_WIFI_DOWN: return "WIFI_DOWN";
    case MA_LINK_CONNECTING: return "CONNECTING";
    case MA_LINK_UP: return "UP";
    case MA_LINK_HA_DOWN: return "HA_DOWN";
    case MA_LINK_AUTH_FAILED: return "AUTH_FAILED";
    }
    return "?";
}

static const char *phase_name(ma_ha_link_phase_t p)
{
    switch (p) {
    case MA_LINK_PH_IDLE: return "idle";
    case MA_LINK_PH_CONNECTING: return "connecting";
    case MA_LINK_PH_AUTH: return "auth";
    case MA_LINK_PH_LIST: return "list";
    case MA_LINK_PH_UP: return "up";
    }
    return "?";
}

static const char *msg_kind(const ma_ha_msg_t *m)
{
    switch (m->kind) {
    case MA_HA_MSG_RESULT: return "result";
    case MA_HA_MSG_EVENT: return "event";
    default: return "other";
    }
}

/* The new sends, built the way the glue builds them (ma_ha_link_core_build). */
static void print_send(const ma_ha_link_out_t *x)
{
    static const struct {
        ma_ha_link_send_t send;
        ma_ha_link_cmd_t cmd;
        const char *name;
    } table[] = {
        {MA_LINK_SEND_SUBSCRIBE_ENTITIES, MA_LINK_CMD_SUBSCRIBE_ENTITIES, "SUBSCRIBE_ENTITIES"},
        {MA_LINK_SEND_RENDER_TEMPLATE, MA_LINK_CMD_RENDER_TEMPLATE, "RENDER_TEMPLATE"},
        {MA_LINK_SEND_OCCUPANCY, MA_LINK_CMD_CALL_SERVICE, "OCCUPANCY"},
        {MA_LINK_SEND_UNSUBSCRIBE_ENTITIES, MA_LINK_CMD_UNSUBSCRIBE, "UNSUBSCRIBE_ENTITIES"},
    };
    for (size_t i = 0; i < sizeof table / sizeof table[0]; i++) {
        if (table[i].send == x->send_kind) {
            char msg[1024];
            const int len = ma_ha_link_core_build(&g_c, table[i].cmd, x->id, NULL, x->arg, msg, sizeof msg);
            printf("SEND %s %s", table[i].name, len > 0 ? msg : "BUILD_FAILED");
            return;
        }
    }
    printf("SEND ?");
}

static void print_outs(const ma_ha_link_outs_t *o)
{
    if (o->n == 0) {
        printf("none\n");
        return;
    }
    for (size_t i = 0; i < o->n; i++) {
        const ma_ha_link_out_t *x = &o->o[i];
        if (i > 0) {
            printf("\t");
        }
        switch (x->act) {
        case MA_LINK_OUT_OPEN_TRANSPORT: printf("open"); break;
        case MA_LINK_OUT_CLOSE_TRANSPORT: printf("close"); break;
        case MA_LINK_OUT_SEND_TEXT:
            if (x->send_kind == MA_LINK_SEND_AUTH) {
                printf("send:auth");
            } else if (x->send_kind == MA_LINK_SEND_AGENT_LIST) {
                printf("send:agents:%u", x->id);
            } else if (x->send_kind == MA_LINK_SEND_PIPELINE_LIST) {
                printf("send:list:%u", x->id);
            } else {
                print_send(x);
            }
            break;
        case MA_LINK_OUT_ENTITY:
            printf("OUT ENTITY %s %s", x->entity_kind == MA_LINK_ENTITY_QUESTION ? "question" : "control",
                   x->json);
            break;
        case MA_LINK_OUT_SATELLITE:
            printf("OUT SATELLITE %s", x->json[0] != '\0' ? x->json : "-");
            break;
        case MA_LINK_OUT_STATUS: printf("status:%s", status_name(x->status)); break;
        case MA_LINK_OUT_DELIVER:
            printf("deliver:%s:%u", msg_kind(x->msg), x->msg->id);
            if (x->msg->kind == MA_HA_MSG_EVENT && x->msg->event == MA_HA_EV_RUN_START) {
                printf(":run-start:handler=%u", x->msg->handler_id);
            }
            break;
        }
    }
    printf("\n");
}

static size_t pending_count(void)
{
    size_t n = 0;
    for (size_t i = 0; i < MA_LINK_PENDING_MAX; i++) {
        if (g_c.pending[i].used) {
            n++;
        }
    }
    return n;
}

int main(void)
{
    static char line[20000];
    ma_ha_link_outs_t outs;
    setvbuf(stdout, NULL, _IOLBF, 0);   /* the test drives some scripts line by line */
    while (fgets(line, sizeof line, stdin) != NULL) {
        size_t n = strlen(line);
        while (n > 0 && (line[n - 1] == '\n' || line[n - 1] == '\r')) {
            line[--n] = '\0';
        }
        char cmd[16] = "";
        unsigned a = 0;
        unsigned b = 0;
        int off = 0;
        if (sscanf(line, "%15s%n", cmd, &off) < 1) {
            continue;
        }
        const char *rest = line + off;
        while (*rest == ' ') {
            rest++;
        }
        ma_ha_link_in_t in;
        memset(&in, 0, sizeof in);

        if (strcmp(cmd, "init") == 0) {
            if (sscanf(rest, "%u %u", &a, &b) == 2) {
                ma_ha_link_core_init(&g_c, a, b);
            }
            printf("ok\n");
            continue;
        }
        if (strcmp(cmd, "info") == 0) {
            printf("status=%s\tphase=%s\tpending=%zu\tpipeline=%s\tengine=%s\tlanguage=%s\tdropped=%u\t"
                   "bad=%u\tattempt=%u\tagents_ok=%d\ttruncated=%d\thelper_errors=%u\tquestions=%u\t"
                   "template_errors=%u\tsat=%s\tagents=",
                   g_c.status_set ? status_name(g_c.status) : "none", phase_name(g_c.phase),
                   pending_count(), g_c.pipeline, g_c.engine, g_c.language, g_c.dropped, g_c.bad,
                   g_c.attempt, g_c.agents_ok, g_c.agents.truncated, g_c.helper_errors, g_c.questions,
                   g_c.template_errors, ma_ha_link_core_satellite_id(&g_c) != NULL
                                            ? ma_ha_link_core_satellite_id(&g_c) : "-");
            for (size_t i = 0; i < g_c.agents.count; i++) {
                printf("%s%s", i > 0 ? "," : "", g_c.agents.agents[i].id);
            }
            const char *auto_agent = ma_ha_link_core_auto_agent(&g_c);
            const char *first_agent = ma_ha_link_core_first_agent(&g_c);
            printf("\tauto=%s\tfirst=%s\n", auto_agent != NULL ? auto_agent : "-",
                   first_agent != NULL ? first_agent : "-");
            continue;
        }
        if (strcmp(cmd, "bld") == 0) {
            char kind[8] = "";
            unsigned id = 0;
            char msg[1024];
            if (sscanf(rest, "%7s %u", kind, &id) < 2) {
                printf("bad\n");
                continue;
            }
            const int len = ma_ha_link_core_build(&g_c, strcmp(kind, "agents") == 0 ? MA_LINK_CMD_AGENT_LIST
                                                                                  : MA_LINK_CMD_PIPELINE_LIST,
                                                  id, NULL, 0, msg, sizeof msg);
            printf("text=%s\n", len > 0 ? msg : "");
            continue;
        }
        if (strcmp(cmd, "abort") == 0) {
            ma_ha_link_core_cmd_abort(&g_c, (uint32_t)strtoul(rest, NULL, 10));
            printf("ok\n");
            continue;
        }
        if (strcmp(cmd, "cmd") == 0) {
            char kind[8] = "";
            unsigned sub = 0;
            int o2 = 0;
            sscanf(rest, "%7s%n", kind, &o2);
            const char *r2 = rest + o2;
            while (*r2 == ' ') {
                r2++;
            }
            ma_ha_link_cmd_t k = MA_LINK_CMD_RUN_STT;
            const char *text = r2;
            char to_agent[96] = "";
            char to_cid[96] = "";
            if (strcmp(kind, "convto") == 0) {
                int o3 = 0;
                sscanf(r2, "%95s %95s%n", to_agent, to_cid, &o3);
                text = r2 + o3;
                while (*text == ' ') {
                    text++;
                }
                k = MA_LINK_CMD_CONVERSATION_TO;
            } else if (strcmp(kind, "conv") == 0) {
                k = MA_LINK_CMD_CONVERSATION;
            } else if (strcmp(kind, "agents") == 0) {
                k = MA_LINK_CMD_AGENT_LIST;   /* the core's own request: a consumer is refused */
            } else if (strcmp(kind, "tts") == 0) {
                k = MA_LINK_CMD_RUN_TTS;
            } else if (strcmp(kind, "unsub") == 0) {
                k = MA_LINK_CMD_UNSUBSCRIBE;
                sub = (unsigned)strtoul(r2, NULL, 10);
            }
            uint32_t id = ma_ha_link_core_cmd_begin(&g_c, k, sub);
            char msg[1024];
            int len = -1;
            if (id != 0 && k == MA_LINK_CMD_CONVERSATION_TO) {
                len = ma_ha_link_core_build_conversation_to(&g_c, id, text, to_agent,
                                                            strcmp(to_cid, "-") == 0 ? NULL : to_cid, msg,
                                                            sizeof msg);
            } else if (id != 0) {
                len = ma_ha_link_core_build(&g_c, k, id, text, sub, msg, sizeof msg);
            }
            printf("id=%u\ttext=%s\n", id, len > 0 ? msg : "");
            continue;
        }
        if (strcmp(cmd, "answer") == 0) {
            unsigned t = 0;
            int o2 = 0;
            if (sscanf(rest, "%u%n", &t, &o2) < 1) {
                printf("bad\n");
                continue;
            }
            const char *text = rest + o2;
            while (*text == ' ') {
                text++;
            }
            const uint32_t id = ma_ha_link_core_cmd_begin(&g_c, MA_LINK_CMD_ANSWER, 0);
            static char msg[2048];
            const int len = id != 0 ? ma_ha_link_core_build(&g_c, MA_LINK_CMD_ANSWER, id, text, 0, msg, sizeof msg)
                                    : -1;
            if (len > 0) {
                printf("SEND ANSWER %s\n", msg);
            } else {
                printf("none\n");
            }
            continue;
        }
        if (strcmp(cmd, "entities") == 0 || strcmp(cmd, "satellite") == 0 || strcmp(cmd, "occupancy") == 0) {
            unsigned t = 0;
            int o2 = 0;
            char w1[160] = "";
            char w2[160] = "";
            if (sscanf(rest, "%u%n", &t, &o2) < 1) {
                printf("bad\n");
                continue;
            }
            const char *r2 = rest + o2;
            if (strcmp(cmd, "satellite") == 0) {
                /* NAME may hold spaces: "satellite NOW NAME... | MANUAL": split on the last space */
                const char *last = strrchr(r2, ' ');
                if (last == NULL || last == r2) {
                    printf("bad\n");
                    continue;
                }
                snprintf(w1, sizeof w1, "%.*s", (int)(last - r2 - (*r2 == ' ' ? 1 : 0)), r2 + (*r2 == ' ' ? 1 : 0));
                snprintf(w2, sizeof w2, "%s", last + 1);
                ma_ha_link_core_set_satellite(&g_c, strcmp(w1, "-") == 0 ? "" : w1,
                                              strcmp(w2, "-") == 0 ? "" : w2, t);
            } else {
                sscanf(r2, "%159s %159s", w1, w2);
                if (strcmp(cmd, "entities") == 0) {
                    ma_ha_link_core_set_entities(&g_c, strcmp(w1, "-") == 0 ? "" : w1,
                                                 strcmp(w2, "-") == 0 ? "" : w2, t);
                } else {
                    ma_ha_link_core_set_occupancy(&g_c, atoi(w1) != 0, t);
                }
            }
            in.kind = MA_LINK_IN_TICK;
            in.now_ms = t;
            ma_ha_link_core_step(&g_c, &in, &outs);
            print_outs(&outs);
            continue;
        }
        if (strcmp(cmd, "until") == 0) {
            unsigned from = 0;
            unsigned to = 0;
            unsigned step = 100;
            if (sscanf(rest, "%u %u %u", &from, &to, &step) < 3 || step == 0) {
                printf("bad\n");
                continue;
            }
            bool found = false;
            for (unsigned t = from; t <= to && !found; t += step) {
                in.kind = MA_LINK_IN_TICK;
                in.now_ms = t;
                ma_ha_link_core_step(&g_c, &in, &outs);
                for (size_t i = 0; i < outs.n; i++) {
                    if (outs.o[i].act == MA_LINK_OUT_OPEN_TRANSPORT) {
                        printf("open\tat=%u\n", t);
                        found = true;
                    }
                }
            }
            if (!found) {
                printf("none\n");
            }
            continue;
        }

        if (sscanf(rest, "%u%n", &a, &off) < 1) {
            printf("bad\n");
            continue;
        }
        in.now_ms = a;
        const char *arg = rest + off;
        while (*arg == ' ') {
            arg++;
        }
        if (strcmp(cmd, "wifi") == 0) {
            in.kind = MA_LINK_IN_WIFI;
            in.flag = atoi(arg) != 0;
        } else if (strcmp(cmd, "cfg") == 0) {
            in.kind = MA_LINK_IN_CONFIGURED;
            in.flag = atoi(arg) != 0;
            while (*arg != '\0' && *arg != ' ') {
                arg++;
            }
            while (*arg == ' ') {
                arg++;
            }
            in.text = arg;
        } else if (strcmp(cmd, "open") == 0) {
            in.kind = MA_LINK_IN_TRANSPORT_OPEN;
        } else if (strcmp(cmd, "closed") == 0) {
            in.kind = MA_LINK_IN_TRANSPORT_CLOSED;
        } else if (strcmp(cmd, "pause") == 0) {
            in.kind = MA_LINK_IN_PAUSE;
        } else if (strcmp(cmd, "resume") == 0) {
            in.kind = MA_LINK_IN_RESUME;
        } else if (strcmp(cmd, "tick") == 0) {
            in.kind = MA_LINK_IN_TICK;
        } else if (strcmp(cmd, "text") == 0) {
            in.kind = MA_LINK_IN_TEXT;
            in.text = arg;
            in.len = strlen(arg);
        } else {
            printf("bad\n");
            continue;
        }
        ma_ha_link_core_step(&g_c, &in, &outs);
        print_outs(&outs);
    }
    return 0;
}
