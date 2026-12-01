/* Host harness for components/ma_ha_proto, driven by tools/ci/test_ma_ha_proto_host.py.
 * Test data only; every subcommand prints one tab-separated line per input.
 *
 *   turn BASE              stdin: one HA wire message per line -> decoded fields per line
 *   conv                   stdin: one conversation result per line -> decoded fields per line
 *   pipelines              stdin: one pipeline/list result per line -> count, dropped, preferred, entries
 *   agents                 stdin: one agent/list result per line -> count, truncated, agent=ID|NAME entries
 *   url URL                ma_ha_url_validate and ma_ha_ws_url
 *   url-same A B           ma_ha_url_same (1 or 0)
 *   token-usable URL LOCAL REMOTE   ma_ha_token_usable_for (- is empty)
 *   token-clear OLD_LOCAL OLD_REMOTE NEW_LOCAL NEW_REMOTE NEW_TOKEN
 *                          ma_ha_token_must_clear (- is empty, + is "slot not set": NULL)
 *   entity-id ID DOMAINS   ma_ha_entity_id_valid (DOMAINS is a comma list; - is none, any domain)
 *   mime MIME PATH         ma_ha_mime_matches_ext
 *   cause STAGE TLS_ERR TLS_STACK CERT HTTP ERRNO AUTH ROOT   cause name
 *   backoff ATTEMPT RAND   ma_backoff_next_ms
 *   build KIND CAP ARGS    run the builder KIND into a CAP-byte buffer; prints rc, then the JSON
 *                          (conversation: ID TEXT LANG|- AGENT|- [CONVID|- [SATELLITE|-]])
 *                          (call-service: ID DOMAIN SERVICE ENTITY VALUE|-; subscribe-entities: ID E1[,E2..];
 *                          render-template: ID NAME)
 *   entities               stdin: one subscribe_entities event message per line -> rc=N, then one
 *                          ENTITY|STATE|initial|removed field per callback
 *   template               stdin: one render_template event message per line -> rc=N and result=TEXT
 *   sat-name NAME          ma_ha_sat_name_valid (1 or 0)
 *   frame HANDLER SAMPLES  PCM frame of SAMPLES samples (value i) -> rc and hex of the first 8 bytes
 *   frame-end HANDLER      end frame -> rc and hex
 *   rebase SPEECH BASE     ma_tts_rebase -> ok/reject, target, rebased
 */
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ma_ha_proto.h"

static const char *kind_name(ma_ha_msg_kind_t k)
{
    static const char *const n[] = {"AUTH_REQUIRED", "AUTH_OK", "AUTH_INVALID", "RESULT", "EVENT", "PONG", "UNKNOWN"};
    return (unsigned)k < sizeof n / sizeof n[0] ? n[k] : "?";
}

static const char *event_name(ma_ha_event_kind_t k)
{
    static const char *const n[] = {"RUN_START", "STT_START", "STT_VAD_START", "STT_VAD_END", "STT_END",
                                    "INTENT_OTHER", "TTS_START", "TTS_END", "RUN_END", "ERROR", "OTHER", "ENTITIES",
                                    "TEMPLATE"};
    return (unsigned)k < sizeof n / sizeof n[0] ? n[k] : "?";
}

static const char *or_null(const char *s)
{
    return strcmp(s, "-") == 0 ? NULL : s;
}

static int cmd_turn(const char *base)
{
    static char line[MA_HA_JSON_MAX + 64];
    while (fgets(line, sizeof line, stdin) != NULL) {
        size_t n = strlen(line);
        while (n > 0 && (line[n - 1] == '\n' || line[n - 1] == '\r')) {
            n--;
        }
        ma_ha_msg_t m;
        const int rc = ma_ha_parse(line, n, &m);
        if (rc != 0) {
            printf("rc=%d\n", rc);
            continue;
        }
        printf("rc=0\tkind=%s\tevent=%s\tid=%u\tsuccess=%d\thandler=%u\terror=%s\tversion=%s\ttext=%s\turl=%s\tmime=%s\ttruncated=%d",
               kind_name(m.kind), m.kind == MA_HA_MSG_EVENT ? event_name(m.event) : "-", (unsigned)m.id,
               m.success, (unsigned)m.handler_id, m.error_code, m.ha_version, m.text, m.url, m.mime,
               m.text_truncated);
        if (m.url[0] != '\0') {
            char target[MA_HA_URL_MAX + 64];
            bool rebased = false;
            const bool ok = ma_tts_rebase(m.url, base, target, sizeof target, &rebased);
            printf("\tfetch=%s\trebased=%d", ok ? target : "REJECT", rebased);
        }
        printf("\n");
    }
    return 0;
}

static int cmd_conv(void)
{
    static char line[MA_HA_JSON_MAX + 64];
    while (fgets(line, sizeof line, stdin) != NULL) {
        size_t n = strlen(line);
        while (n > 0 && (line[n - 1] == '\n' || line[n - 1] == '\r')) {
            n--;
        }
        ma_conv_result_t c;
        const int rc = ma_ha_parse_conversation(line, n, &c);
        if (rc != 0) {
            printf("rc=%d\n", rc);
            continue;
        }
        printf("rc=0\tresponse_type=%s\tcode=%s\tconversation_id=%s\tspeech=%s\ttruncated=%d\n", c.response_type,
               c.code, c.conversation_id, c.speech, c.speech_truncated);
    }
    return 0;
}

static int cmd_pipelines(void)
{
    static char line[MA_HA_JSON_MAX + 64];
    static ma_ha_pipeline_list_t list;
    while (fgets(line, sizeof line, stdin) != NULL) {
        size_t n = strlen(line);
        while (n > 0 && (line[n - 1] == '\n' || line[n - 1] == '\r')) {
            n--;
        }
        const int rc = ma_ha_parse_pipeline_list(line, n, &list);
        if (rc != 0) {
            printf("rc=%d\n", rc);
            continue;
        }
        printf("rc=0\tcount=%zu\tdropped=%u\tpreferred=%s", list.count, list.dropped, list.preferred);
        for (size_t i = 0; i < list.count; i++) {
            const ma_ha_pipeline_t *p = &list.pipelines[i];
            printf("\t%s|%s|%s|%s|%s", p->id, p->name, p->language, p->conversation_engine, p->conversation_language);
        }
        printf("\n");
    }
    return 0;
}

static int cmd_agents(void)
{
    static char line[MA_HA_JSON_MAX + 64];
    static ma_ha_agent_list_t list;
    while (fgets(line, sizeof line, stdin) != NULL) {
        size_t n = strlen(line);
        while (n > 0 && (line[n - 1] == '\n' || line[n - 1] == '\r')) {
            n--;
        }
        const int rc = ma_ha_parse_agent_list(line, n, &list);
        if (rc != 0) {
            printf("rc=%d\tcount=%zu\n", rc, list.count);
            continue;
        }
        printf("rc=0\tcount=%zu\ttruncated=%d", list.count, list.truncated);
        for (size_t i = 0; i < list.count; i++) {
            printf("\tagent=%s|%s", list.agents[i].id, list.agents[i].name);
        }
        printf("\n");
    }
    return 0;
}

static int cmd_url(const char *url)
{
    ma_ha_url_t u;
    if (!ma_ha_url_validate(url, &u)) {
        printf("reject\n");
        return 0;
    }
    char ws[MA_HA_BASE_URL_MAX + 40];
    const int n = ma_ha_ws_url(&u, ws, sizeof ws);
    char tiny[8];
    printf("ok\ttls=%d\thost=%s\tport=%u\tws=%s\ttiny=%d\n", u.tls, u.host, (unsigned)u.port, n >= 0 ? ws : "-",
           ma_ha_ws_url(&u, tiny, sizeof tiny));
    return 0;
}

static int cmd_cause(char **a)
{
    ma_ha_cause_in_t in;
    memset(&in, 0, sizeof in);
    in.stage = (int32_t)strtol(a[0], NULL, 0);
    in.tls_err = (int32_t)strtol(a[1], NULL, 0);
    in.tls_stack_err = (int32_t)strtol(a[2], NULL, 0);
    in.cert_flags = (uint32_t)strtoul(a[3], NULL, 0);
    in.http_status = (int32_t)strtol(a[4], NULL, 0);
    in.sock_errno = (int32_t)strtol(a[5], NULL, 0);
    in.auth_result = (int32_t)strtol(a[6], NULL, 0);
    in.ha_api_root = (int32_t)strtol(a[7], NULL, 0);
    printf("%s\n", ma_ha_cause_name(ma_ha_cause_from(&in)));
    return 0;
}

static int cmd_build(int argc, char **argv)
{
    /* argv: KIND CAP ARGS... */
    if (argc < 2) {
        return 2;
    }
    const char *kind = argv[0];
    const size_t cap = (size_t)strtoul(argv[1], NULL, 10);
    char *out = malloc(cap + 1);
    if (out == NULL) {
        return 2;
    }
    argv += 2;
    argc -= 2;
    int rc = -99;
    if (strcmp(kind, "auth") == 0 && argc >= 1) {
        rc = ma_ha_build_auth(out, cap, argv[0]);
    } else if (strcmp(kind, "current-user") == 0 && argc >= 1) {
        rc = ma_ha_build_current_user(out, cap, (uint32_t)strtoul(argv[0], NULL, 10));
    } else if (strcmp(kind, "pipeline-list") == 0 && argc >= 1) {
        rc = ma_ha_build_pipeline_list(out, cap, (uint32_t)strtoul(argv[0], NULL, 10));
    } else if (strcmp(kind, "agent-list") == 0 && argc >= 2) {   /* ID LANG|- */
        rc = ma_ha_build_agent_list(out, cap, (uint32_t)strtoul(argv[0], NULL, 10), or_null(argv[1]));
    } else if (strcmp(kind, "ping") == 0 && argc >= 1) {
        rc = ma_ha_build_ping(out, cap, (uint32_t)strtoul(argv[0], NULL, 10));
    } else if (strcmp(kind, "unsubscribe") == 0 && argc >= 2) {
        rc = ma_ha_build_unsubscribe(out, cap, (uint32_t)strtoul(argv[0], NULL, 10), (uint32_t)strtoul(argv[1], NULL, 10));
    } else if (strcmp(kind, "run-stt") == 0 && argc >= 4) {   /* ID PIPELINE|- RATE TIMEOUT */
        rc = ma_ha_build_run_stt(out, cap, (uint32_t)strtoul(argv[0], NULL, 10), or_null(argv[1]),
                                 (uint32_t)strtoul(argv[2], NULL, 10), (uint32_t)strtoul(argv[3], NULL, 10));
    } else if (strcmp(kind, "run-tts") == 0 && argc >= 4) {   /* ID PIPELINE|- TEXT TIMEOUT */
        rc = ma_ha_build_run_tts(out, cap, (uint32_t)strtoul(argv[0], NULL, 10), or_null(argv[1]), argv[2],
                                 (uint32_t)strtoul(argv[3], NULL, 10));
    } else if (strcmp(kind, "conversation") == 0 && argc >= 4) {   /* ID TEXT LANG|- AGENT|- [CONVID|-] */
        rc = ma_ha_build_conversation(out, cap, (uint32_t)strtoul(argv[0], NULL, 10), argv[1], or_null(argv[2]),
                                      or_null(argv[3]), argc >= 5 ? or_null(argv[4]) : NULL,
                                      argc >= 6 ? or_null(argv[5]) : NULL);
    } else if (strcmp(kind, "call-service") == 0 && argc >= 5) {   /* ID DOMAIN SERVICE ENTITY VALUE|- */
        rc = ma_ha_build_call_service(out, cap, (uint32_t)strtoul(argv[0], NULL, 10), argv[1], argv[2], argv[3],
                                      or_null(argv[4]));
    } else if (strcmp(kind, "subscribe-entities") == 0 && argc >= 2) {   /* ID E1,E2 */
        const char *ids[16];
        size_t n = 0;
        char list[512];
        snprintf(list, sizeof list, "%s", argv[1]);
        for (char *t = strtok(list, ","); t != NULL && n < 16; t = strtok(NULL, ",")) {
            ids[n++] = t;
        }
        rc = ma_ha_build_subscribe_entities(out, cap, (uint32_t)strtoul(argv[0], NULL, 10), ids, n);
    } else if (strcmp(kind, "render-template") == 0 && argc >= 2) {   /* ID NAME */
        rc = ma_ha_build_render_template(out, cap, (uint32_t)strtoul(argv[0], NULL, 10), argv[1]);
    } else {
        free(out);
        return 2;
    }
    printf("%d\t%s\n", rc, rc >= 0 ? out : "");
    free(out);
    return 0;
}


static void entity_row(void *ctx, const char *id, const char *state, bool initial, bool removed)
{
    char *rows = ctx;
    const size_t used = strlen(rows);
    snprintf(rows + used, 4096 - used, "\t%s|%s|%d|%d", id, state, initial, removed);
}

static int cmd_entities(void)
{
    static char line[MA_HA_JSON_MAX + 64];
    static char rows[4096];
    while (fgets(line, sizeof line, stdin) != NULL) {
        size_t n = strlen(line);
        while (n > 0 && (line[n - 1] == '\n' || line[n - 1] == '\r')) {
            n--;
        }
        rows[0] = '\0';
        const int rc = ma_ha_parse_entities_event(line, n, entity_row, rows);
        printf("rc=%d%s\n", rc, rows);
    }
    return 0;
}

static int cmd_template(void)
{
    static char line[MA_HA_JSON_MAX + 64];
    while (fgets(line, sizeof line, stdin) != NULL) {
        size_t n = strlen(line);
        while (n > 0 && (line[n - 1] == '\n' || line[n - 1] == '\r')) {
            n--;
        }
        char result[300];
        const int rc = ma_ha_parse_template_event(line, n, result, sizeof result);
        printf("rc=%d\tresult=%s\n", rc, result);
    }
    return 0;
}

static int cmd_frame(const char *handler, const char *samples)
{
    const size_t n = (size_t)strtoul(samples, NULL, 10);
    int16_t *pcm = malloc((n + 1) * sizeof *pcm);
    uint8_t *out = malloc(1 + 2 * n + 8);
    if (pcm == NULL || out == NULL) {
        return 2;
    }
    for (size_t i = 0; i < n; i++) {
        pcm[i] = (int16_t)(i + 0x0102);   /* sample 0 is 0x0102: bytes 02 01 on the wire */
    }
    const size_t len = ma_ha_pcm_frame(out, 1 + 2 * n, (uint8_t)strtoul(handler, NULL, 10), pcm, n);
    printf("%zu\t", len);
    for (size_t i = 0; i < len && i < 8; i++) {
        printf("%02x", out[i]);
    }
    printf("\t%zu\n", ma_ha_pcm_frame(out, 2 * n, 1, pcm, n));   /* one byte short: must be 0 */
    free(pcm);
    free(out);
    return 0;
}

static int cmd_frame_end(const char *handler)
{
    uint8_t out[4];
    const size_t len = ma_ha_end_frame(out, sizeof out, (uint8_t)strtoul(handler, NULL, 10));
    printf("%zu\t%02x\n", len, len ? out[0] : 0);
    return 0;
}

static int cmd_rebase(const char *speech, const char *base)
{
    char out[MA_HA_URL_MAX + 64];
    bool rebased = true;
    const bool ok = ma_tts_rebase(speech, base, out, sizeof out, &rebased);
    printf("%s\t%s\t%d\n", ok ? "ok" : "reject", ok ? out : "", rebased);
    return 0;
}

/* "-" is an empty address, "+" is a slot the save does not set (NULL). */
static const char *slot_arg(const char *v)
{
    if (strcmp(v, "+") == 0) {
        return NULL;
    }
    return strcmp(v, "-") == 0 ? "" : v;
}

int main(int argc, char **argv)
{
    if (argc < 2) {
        return 2;
    }
    const char *cmd = argv[1];
    if (strcmp(cmd, "turn") == 0 && argc >= 3) {
        return cmd_turn(argv[2]);
    }
    if (strcmp(cmd, "pipelines") == 0) {
        return cmd_pipelines();
    }
    if (strcmp(cmd, "agents") == 0) {
        return cmd_agents();
    }
    if (strcmp(cmd, "url") == 0 && argc >= 3) {
        return cmd_url(argv[2]);
    }
    if (strcmp(cmd, "url-same") == 0 && argc >= 4) {
        printf("%d\n", ma_ha_url_same(argv[2], argv[3]));
        return 0;
    }
    if (strcmp(cmd, "token-usable") == 0 && argc >= 5) {
        printf("%d\n", ma_ha_token_usable_for(slot_arg(argv[2]), slot_arg(argv[3]), slot_arg(argv[4])));
        return 0;
    }
    if (strcmp(cmd, "token-clear") == 0 && argc >= 7) {
        printf("%d\n", ma_ha_token_must_clear(slot_arg(argv[2]), slot_arg(argv[3]), slot_arg(argv[4]),
                                              slot_arg(argv[5]), atoi(argv[6]) != 0));
        return 0;
    }
    if (strcmp(cmd, "entity-id") == 0 && argc >= 4) {
        const char *doms[8];
        size_t n = 0;
        char list[128];
        snprintf(list, sizeof list, "%s", argv[3]);
        if (strcmp(list, "-") != 0) {
            for (char *t = strtok(list, ","); t != NULL && n < 8; t = strtok(NULL, ",")) {
                doms[n++] = t;
            }
        }
        printf("%d\n", ma_ha_entity_id_valid(argv[2], doms, n));
        return 0;
    }
    if (strcmp(cmd, "mime") == 0 && argc >= 4) {
        printf("%d\n", ma_ha_mime_matches_ext(argv[2], argv[3]));
        return 0;
    }
    if (strcmp(cmd, "cause") == 0 && argc >= 10) {
        return cmd_cause(argv + 2);
    }
    if (strcmp(cmd, "cause-name") == 0 && argc >= 3) {
        printf("%s\n", ma_ha_cause_name((ma_ha_cause_t)strtol(argv[2], NULL, 10)));
        return 0;
    }
    if (strcmp(cmd, "backoff") == 0 && argc >= 4) {
        printf("%u\n", (unsigned)ma_backoff_next_ms((uint32_t)strtoul(argv[2], NULL, 10), (uint32_t)strtoul(argv[3], NULL, 10)));
        return 0;
    }
    if (strcmp(cmd, "conv") == 0) {
        return cmd_conv();
    }
    if (strcmp(cmd, "entities") == 0) {
        return cmd_entities();
    }
    if (strcmp(cmd, "template") == 0) {
        return cmd_template();
    }
    if (strcmp(cmd, "sat-name") == 0 && argc >= 3) {
        printf("%d\n", ma_ha_sat_name_valid(argv[2]));
        return 0;
    }
    if (strcmp(cmd, "build") == 0) {
        return cmd_build(argc - 2, argv + 2);
    }
    if (strcmp(cmd, "frame") == 0 && argc >= 4) {
        return cmd_frame(argv[2], argv[3]);
    }
    if (strcmp(cmd, "frame-end") == 0 && argc >= 3) {
        return cmd_frame_end(argv[2]);
    }
    if (strcmp(cmd, "rebase") == 0 && argc >= 4) {
        return cmd_rebase(argv[2], argv[3]);
    }
    return 2;
}
