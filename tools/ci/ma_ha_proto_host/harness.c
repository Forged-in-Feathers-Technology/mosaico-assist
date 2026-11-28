/* Host harness for components/ma_ha_proto, driven by tools/ci/test_ma_ha_proto_host.py.
 * Test data only; every subcommand prints one tab-separated line per input.
 *
 *   turn BASE              stdin: one HA wire message per line -> decoded fields per line
 *   conv                   stdin: one conversation result per line -> decoded fields per line
 *   build KIND CAP ARGS    run the builder KIND into a CAP-byte buffer; prints rc, then the JSON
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
                                    "INTENT_OTHER", "TTS_START", "TTS_END", "RUN_END", "ERROR", "OTHER"};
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
    } else if (strcmp(kind, "conversation") == 0 && argc >= 4) {   /* ID TEXT LANG|- AGENT|- */
        rc = ma_ha_build_conversation(out, cap, (uint32_t)strtoul(argv[0], NULL, 10), argv[1], or_null(argv[2]),
                                      or_null(argv[3]));
    } else {
        free(out);
        return 2;
    }
    printf("%d\t%s\n", rc, rc >= 0 ? out : "");
    free(out);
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

int main(int argc, char **argv)
{
    if (argc < 2) {
        return 2;
    }
    const char *cmd = argv[1];
    if (strcmp(cmd, "turn") == 0 && argc >= 3) {
        return cmd_turn(argv[2]);
    }
    if (strcmp(cmd, "conv") == 0) {
        return cmd_conv();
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
