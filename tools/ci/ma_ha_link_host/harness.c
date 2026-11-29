/* Host harness for components/ma_ha_link/ma_ha_test_core.c (the pure Test-connection step
 * machine), driven by tools/ci/test_ma_ha_link_host.py. Test data only.
 *
 *   run TOKEN   stdin: one command per line, one result line per command
 *       init NOW
 *       pre NOW STATUS API_ROOT
 *       tr NOW TLS_ERR TLS_STACK CERT_FLAGS HTTP SOCK
 *       ws NOW JSON...
 *       tick NOW
 *     Each prints tab-separated key=value fields: act (none, open_ws, send, done) and, for send,
 *     the built text (the auth text is shown as type and length only: the token is never printed),
 *     and for done the whole result.
 *   precheck URL GIVEN STORED     -> cause name
 *   precheck-slots URL GIVEN LOCAL REMOTE
 *        the Test-connection pre-check as ma_ha_link_test_start composes it, with a token stored:
 *        the stored token counts only when URL is the origin of LOCAL or REMOTE (- is empty)
 *   apiurl URL                    -> the pre-flight URL or "-"
 *   apiroot BODY                  -> 1 or 0
 */
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ma_ha_test_core.h"

static ma_ha_test_t g_t;   /* about 8 KB: static, not on the stack */

static void print_out(const ma_ha_test_output_t *o, const char *token)
{
    switch (o->act) {
    case MA_HA_TEST_ACT_NONE:
        printf("act=none");
        break;
    case MA_HA_TEST_ACT_OPEN_WS:
        printf("act=open_ws");
        break;
    case MA_HA_TEST_ACT_SEND: {
        char msg[512];
        int n = -1;
        if (o->send_kind == MA_HA_TEST_SEND_AUTH) {
            n = ma_ha_build_auth(msg, sizeof msg, token);
            printf("act=send\tkind=auth\tlen=%d", n);   /* never the text */
        } else if (o->send_kind == MA_HA_TEST_SEND_CURRENT_USER) {
            n = ma_ha_build_current_user(msg, 160, o->send_id);
            printf("act=send\tkind=current_user\tid=%u\ttext=%s", o->send_id, n > 0 ? msg : "");
        } else if (o->send_kind == MA_HA_TEST_SEND_AGENT_LIST) {
            n = ma_ha_build_agent_list(msg, 160, o->send_id, ma_ha_test_agent_language(&g_t));
            printf("act=send\tkind=agent_list\tid=%u\ttext=%s", o->send_id, n > 0 ? msg : "");
        } else {
            n = ma_ha_build_pipeline_list(msg, 160, o->send_id);
            printf("act=send\tkind=pipeline_list\tid=%u\ttext=%s", o->send_id, n > 0 ? msg : "");
        }
        break;
    }
    case MA_HA_TEST_ACT_DONE: {
        const ma_ha_test_result_t *r = o->result;
        printf("act=done\tcause=%s\tok=%d\tadmin=%d\thttp=%d\tver=%s\tn=%u\tpreferred=%s\tdropped=%u",
               ma_ha_cause_name(r->cause), r->ok, r->admin, (int)r->http_status, r->ha_version,
               (unsigned)r->list.count, r->list.preferred, r->list.dropped);
        for (size_t i = 0; i < r->list.count; i++) {
            printf("\tp%zu=%s|%s", i, r->list.pipelines[i].id, r->list.pipelines[i].name);
        }
        printf("\tagents_ok=%d\tan=%u\ttrunc=%d", r->agents_ok, (unsigned)r->agents.count,
               r->agents.truncated);
        for (size_t i = 0; i < r->agents.count; i++) {
            printf("\ta%zu=%s|%s", i, r->agents.agents[i].id, r->agents.agents[i].name);
        }
        break;
    }
    }
    printf("\n");
}

static int cmd_run(const char *token)
{
    static char line[20000];
    while (fgets(line, sizeof line, stdin) != NULL) {
        size_t n = strlen(line);
        while (n > 0 && (line[n - 1] == '\n' || line[n - 1] == '\r')) {
            line[--n] = '\0';
        }
        char cmd[16] = "";
        unsigned now = 0;
        int off = 0;
        if (sscanf(line, "%15s %u%n", cmd, &now, &off) < 1) {
            continue;
        }
        ma_ha_test_input_t in;
        ma_ha_test_output_t out;
        memset(&in, 0, sizeof in);
        in.now_ms = now;
        if (strcmp(cmd, "init") == 0) {
            ma_ha_test_init(&g_t, now);
            printf("act=init\n");
            continue;
        }
        if (strcmp(cmd, "pre") == 0) {
            int st = 0, root = 0;
            sscanf(line + off, "%d %d", &st, &root);
            in.kind = MA_HA_TEST_IN_PREFLIGHT;
            in.status = st;
            in.api_root = root != 0;
        } else if (strcmp(cmd, "tr") == 0) {
            ma_ha_cause_in_t ci;
            memset(&ci, 0, sizeof ci);
            int te = 0, ts = 0, hs = 0, se = 0;
            unsigned cf = 0;
            sscanf(line + off, "%d %d %u %d %d", &te, &ts, &cf, &hs, &se);
            ci.tls_err = te;
            ci.tls_stack_err = ts;
            ci.cert_flags = cf;
            ci.http_status = hs;
            ci.sock_errno = se;
            in.kind = MA_HA_TEST_IN_TRANSPORT;
            in.transport = &ci;
            ma_ha_test_step(&g_t, &in, &out);
            print_out(&out, token);
            continue;
        } else if (strcmp(cmd, "ws") == 0) {
            const char *text = line + off;
            while (*text == ' ') {
                text++;
            }
            in.kind = MA_HA_TEST_IN_WS_TEXT;
            in.text = text;
            in.len = strlen(text);
        } else if (strcmp(cmd, "tick") == 0) {
            in.kind = MA_HA_TEST_IN_TICK;
        } else {
            return 2;
        }
        ma_ha_test_step(&g_t, &in, &out);
        print_out(&out, token);
    }
    return 0;
}

int main(int argc, char **argv)
{
    if (argc < 2) {
        return 2;
    }
    if (strcmp(argv[1], "run") == 0 && argc == 3) {
        return cmd_run(argv[2]);
    }
    if (strcmp(argv[1], "precheck") == 0 && argc == 5) {
        printf("%s\n", ma_ha_cause_name(ma_ha_test_precheck(strcmp(argv[2], "-") ? argv[2] : "",
                                                            atoi(argv[3]) != 0, atoi(argv[4]) != 0)));
        return 0;
    }
    if (strcmp(argv[1], "precheck-slots") == 0 && argc == 6) {
        const char *url = strcmp(argv[2], "-") ? argv[2] : "";
        const char *local = strcmp(argv[4], "-") ? argv[4] : "";
        const char *remote = strcmp(argv[5], "-") ? argv[5] : "";
        const bool given = atoi(argv[3]) != 0;
        const bool stored = ma_ha_token_usable_for(url, local, remote);
        printf("%s\n", ma_ha_cause_name(ma_ha_test_precheck(url, given, stored)));
        return 0;
    }
    if (strcmp(argv[1], "apiurl") == 0 && argc == 3) {
        ma_ha_url_t parts;
        char out[300];
        if (!ma_ha_url_validate(argv[2], &parts) || ma_ha_test_api_url(&parts, out, sizeof out) < 0) {
            printf("-\n");
        } else {
            printf("%s\n", out);
        }
        return 0;
    }
    if (strcmp(argv[1], "apiroot") == 0 && argc == 3) {
        printf("%d\n", ma_ha_test_body_is_api_root(argv[2], strlen(argv[2])) ? 1 : 0);
        return 0;
    }
    return 2;
}
