/* Host harness for components/ma_agent/ma_agent_core.c, driven by tools/ci/test_ma_agent_host.py one
 * command per stdin line. The ESP-Claw side is a script: no request text or reply text beyond the
 * test strings below exists in this process.
 *
 *   init WAIT_MS                 core init (receive wait for the in-flight id)
 *   setnext ID                   next request id the core hands out (wrap tests)
 *   postfail 0|1                 the next post fails
 *   resp ID ok TEXT... | resp ID okempty | resp ID err MESSAGE... | resp ID errempty
 *   submit TURN NOW TEXT...      core submit
 *   adopt ID | cancel TURN | restart | release
 *   step NOW                     one step; prints the event or "none"
 *   stats | inflight
 *   map TEXT...                  error mapping ("-" is NULL)
 *   ready KEY PROVIDER           readiness ("-" is empty)
 *   auth CHANNEL VOICE GROUP     authorize ("-" is NULL, VOICE is 0|1)
 *   prompt                       length and the required phrases
 * Each command prints one line of tab-separated items: the ops calls made (post:ID, rx:ID:wN:got|none,
 * cancel:ID, free:ID) and then the result.
 */
#include <stdarg.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ma_agent_core.h"

#define MAX_RESP 32

typedef struct {
    uint32_t id;
    bool ok;
    bool has_text;
    char text[128];
    bool has_err;
    char err[128];
    bool used;
} scripted_t;

typedef struct {
    scripted_t resp[MAX_RESP];
    int n_resp;
    bool postfail;
    uint32_t cur_id;
    char log[2048];
} fake_t;

static fake_t g_f;
static ma_agent_core_t g_core;

static void logf_(const char *fmt, ...) __attribute__((format(printf, 1, 2)));

static void logf_(const char *fmt, ...)
{
    size_t n = strlen(g_f.log);
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(g_f.log + n, sizeof g_f.log - n, fmt, ap);
    va_end(ap);
}

static int op_post(void *ctx, const char *text, uint32_t id)
{
    (void)ctx;
    (void)text;
    if (g_f.postfail) {
        g_f.postfail = false;
        logf_("postfail:%X\t", (unsigned)id);
        return -1;
    }
    logf_("post:%X\t", (unsigned)id);
    return 0;
}

static int op_receive(void *ctx, uint32_t id, uint32_t wait_ms, ma_agent_resp_t *out)
{
    (void)ctx;
    for (int i = 0; i < g_f.n_resp; i++) {
        scripted_t *s = &g_f.resp[i];
        if (!s->used && s->id == id) {
            s->used = true;
            g_f.cur_id = id;
            out->ok = s->ok;
            out->text = s->has_text ? s->text : NULL;
            out->error_message = s->has_err ? s->err : NULL;
            logf_("rx:%X:w%u:got\t", (unsigned)id, (unsigned)wait_ms);
            return 0;
        }
    }
    logf_("rx:%X:w%u:none\t", (unsigned)id, (unsigned)wait_ms);
    return -1;
}

static int op_cancel(void *ctx, uint32_t id)
{
    (void)ctx;
    logf_("cancel:%X\t", (unsigned)id);
    return 0;
}

static void op_free(void *ctx, ma_agent_resp_t *r)
{
    (void)ctx;
    (void)r;
    logf_("free:%X\t", (unsigned)g_f.cur_id);
}

static const ma_agent_ops_t OPS = {op_post, op_receive, op_cancel, op_free};

static const char *err_name(ma_agent_err_t e)
{
    switch (e) {
    case MA_AGENT_OK: return "OK";
    case MA_AGENT_ERR_NO_KEY: return "NO_KEY";
    case MA_AGENT_ERR_KEY_REJECTED: return "KEY_REJECTED";
    case MA_AGENT_ERR_UNREACHABLE: return "UNREACHABLE";
    case MA_AGENT_ERR_TIMEOUT: return "TIMEOUT";
    }
    return "?";
}

static const char *arg_or_null(const char *s)
{
    return strcmp(s, "-") == 0 ? NULL : s;
}

static void finish(const char *result)
{
    printf("%s%s\n", g_f.log, result);
    g_f.log[0] = '\0';
}

int main(void)
{
    char line[1024];
    ma_agent_core_init(&g_core, 200);
    while (fgets(line, sizeof line, stdin) != NULL) {
        line[strcspn(line, "\r\n")] = '\0';
        char *cmd = strtok(line, " ");
        char *rest = strtok(NULL, "");   /* everything after the command */
        char buf[1024];
        if (cmd == NULL) {
            finish("empty");
            continue;
        }
        snprintf(buf, sizeof buf, "%s", rest != NULL ? rest : "");

        if (strcmp(cmd, "init") == 0) {
            memset(&g_f, 0, sizeof g_f);
            ma_agent_core_init(&g_core, (uint32_t)strtoul(buf, NULL, 10));
            finish("ok");
        } else if (strcmp(cmd, "setnext") == 0) {
            g_core.next_id = (uint32_t)strtoul(buf, NULL, 16);
            finish("ok");
        } else if (strcmp(cmd, "postfail") == 0) {
            g_f.postfail = buf[0] == '1';
            finish("ok");
        } else if (strcmp(cmd, "resp") == 0 && g_f.n_resp < MAX_RESP) {
            scripted_t *s = &g_f.resp[g_f.n_resp++];
            char *save = NULL;
            char *id = strtok_r(buf, " ", &save);
            char *kind = strtok_r(NULL, " ", &save);
            char *text = strtok_r(NULL, "", &save);
            memset(s, 0, sizeof *s);
            s->id = (uint32_t)strtoul(id, NULL, 16);
            if (strcmp(kind, "ok") == 0) {
                s->ok = true;
                s->has_text = true;
                snprintf(s->text, sizeof s->text, "%s", text != NULL ? text : "");
            } else if (strcmp(kind, "okempty") == 0) {
                s->ok = true;
                s->has_text = true;
            } else if (strcmp(kind, "err") == 0) {
                s->has_err = true;
                snprintf(s->err, sizeof s->err, "%s", text != NULL ? text : "");
            }
            finish("ok");
        } else if (strcmp(cmd, "submit") == 0) {
            char *save = NULL;
            uint32_t turn = (uint32_t)strtoul(strtok_r(buf, " ", &save), NULL, 10);
            uint32_t now = (uint32_t)strtoul(strtok_r(NULL, " ", &save), NULL, 10);
            char *text = strtok_r(NULL, "", &save);
            char res[64];
            snprintf(res, sizeof res, "submit:%s", err_name(ma_agent_core_submit(&g_core, &OPS, NULL, turn,
                                                                                   text != NULL ? text : "", now)));
            finish(res);
        } else if (strcmp(cmd, "adopt") == 0) {
            ma_agent_core_adopt_id(&g_core, (uint32_t)strtoul(buf, NULL, 16));
            finish("ok");
        } else if (strcmp(cmd, "cancel") == 0) {
            ma_agent_core_cancel(&g_core, &OPS, NULL, (uint32_t)strtoul(buf, NULL, 10));
            finish("ok");
        } else if (strcmp(cmd, "restart") == 0) {
            ma_agent_core_restart(&g_core, &OPS, NULL);
            finish("ok");
        } else if (strcmp(cmd, "release") == 0) {
            ma_agent_core_release(&g_core, &OPS, NULL);
            finish("ok");
        } else if (strcmp(cmd, "step") == 0) {
            ma_agent_event_t ev;
            memset(&ev, 0, sizeof ev);
            char res[256];
            if (ma_agent_core_step(&g_core, &OPS, NULL, (uint32_t)strtoul(buf, NULL, 10), &ev)) {
                if (ev.reply) {
                    snprintf(res, sizeof res, "event:turn=%u:reply:%s", (unsigned)ev.turn_id, ev.text);
                } else {
                    snprintf(res, sizeof res, "event:turn=%u:error:%s", (unsigned)ev.turn_id, err_name(ev.err));
                }
                ma_agent_core_release(&g_core, &OPS, NULL);   /* the glue releases after its callback */
                finish(res);
            } else {
                finish("none");
            }
        } else if (strcmp(cmd, "stats") == 0) {
            ma_agent_stats_t st;
            char res[200];
            ma_agent_core_stats(&g_core, &st);
            snprintf(res, sizeof res, "posted=%u replied=%u errors=%u cancelled=%u drained=%u drain_lost=%u abandoned=%u",
                     (unsigned)st.posted, (unsigned)st.replied, (unsigned)st.errors, (unsigned)st.cancelled,
                     (unsigned)st.drained, (unsigned)st.drain_lost, (unsigned)g_core.n_abandoned);
            finish(res);
        } else if (strcmp(cmd, "inflight") == 0) {
            char res[32];
            snprintf(res, sizeof res, "%X", (unsigned)ma_agent_core_inflight_id(&g_core));
            finish(res);
        } else if (strcmp(cmd, "map") == 0) {
            finish(err_name(ma_agent_map_error(arg_or_null(buf))));
        } else if (strcmp(cmd, "ready") == 0) {
            char *save = NULL;
            char *key = strtok_r(buf, " ", &save);
            char *prov = strtok_r(NULL, " ", &save);
            const char *k = strcmp(key, "-") == 0 ? "" : key;
            const char *p = prov == NULL || strcmp(prov, "-") == 0 ? "" : prov;
            finish(ma_agent_readiness(k, p) == MA_AGENT_READY ? "ready" : "no_key");
        } else if (strcmp(cmd, "auth") == 0) {
            char *save = NULL;
            char *chan = strtok_r(buf, " ", &save);
            char *voice = strtok_r(NULL, " ", &save);
            char *group = strtok_r(NULL, " ", &save);
            finish(ma_agent_authorize(arg_or_null(chan), voice[0] == '1', arg_or_null(group)) ? "allow" : "deny");
        } else if (strcmp(cmd, "prompt") == 0) {
            const char *p = ma_agent_voice_prompt();
            char res[256];
            snprintf(res, sizeof res, "len=%zu one_to_three=%d plain_text=%d no_markdown=%d never_delegate=%d ha_call_tool=%d",
                     strlen(p), strstr(p, "one to three") != NULL, strstr(p, "plain text") != NULL,
                     strstr(p, "no markdown") != NULL, strstr(p, "Never delegate") != NULL,
                     strstr(p, "ha_call_tool") != NULL);
            finish(res);
        } else {
            finish("unknown");
        }
    }
    return 0;
}
