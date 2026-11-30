/*
 * ma_agent_screen_cap: the cap_screen group with one tool, screen_show (plan 04-17, UI-04, D-11, D-12).
 *
 * The agent fills five fixed widgets and never draws: the arguments go through the spec validator
 * (which rejects any style, position or code key) with ma_face_sanitize, then the registered handler
 * (main sets it to ma_voice_screen_request) asks the hub's arbiter. This runs on the ESP-Claw core task:
 * it never touches LVGL and never blocks for longer than the handler's timeout.
 *
 * Logs carry counters only, never screen text.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "claw_cap.h"
#include "esp_log.h"
#include "ma_agent.h"
#include "ma_face.h"
#include "ma_screen_spec.h"

static const char *TAG = "ma_agent_scr";

#define VERDICT_WAIT_MS 500 /* the hub's verdict: past this the answer is busy and the hub drops the request */

static volatile ma_agent_screen_handler_t s_handler;
static volatile uint32_t s_invalid;   /* specs the validator rejected (MASCR) */
static volatile uint32_t s_truncated; /* specs shown with some text cut (MASCR) */

void ma_agent_screen_stats(uint32_t *invalid, uint32_t *truncated)
{
    if (invalid != NULL) {
        *invalid = s_invalid;
    }
    if (truncated != NULL) {
        *truncated = s_truncated;
    }
}

void ma_agent_set_screen_handler(ma_agent_screen_handler_t fn)
{
    s_handler = fn;
}

static size_t put(char *output, size_t output_size, const char *text, bool cut)
{
    if (output == NULL || output_size == 0) {
        return 0;
    }
    const int n = snprintf(output, output_size, "%s%s", text, cut ? "; some text was cut" : "");
    return n < 0 ? 0 : (size_t)n;
}

static esp_err_t screen_show_execute(const char *input_json, const claw_cap_call_context_t *ctx, char *output,
                                     size_t output_size)
{
    if (input_json == NULL) {
        (void)put(output, output_size, "no arguments", false);
        return ESP_ERR_INVALID_ARG;
    }
    /* heap, not the core task's stack: the spec is about 0.9 KB and the validator needs more */
    ma_screen_spec_t *spec = malloc(sizeof *spec);
    if (spec == NULL) {
        (void)put(output, output_size, "busy: no memory for the screen", false);
        return ESP_ERR_NO_MEM;
    }
    char err[MA_SCR_ERR_MAX + 1] = "";
    uint32_t flags = 0;
    if (ma_screen_spec_parse(input_json, strlen(input_json), ma_face_sanitize, spec, &flags, err, sizeof err) != 0) {
        s_invalid++;
        (void)put(output, output_size, err[0] != '\0' ? err : "invalid screen", false);
        free(spec);
        return ESP_ERR_INVALID_ARG;
    }
    if (spec->kind != MA_SCR_TEXT && spec->kind != MA_SCR_LIST) {
        /* plan 04-18 draws list, number, chart and homie; until then nothing is drawn and the agent says so */
        (void)put(output, output_size, "not available yet: only text screens can be shown", false);
        free(spec);
        return ESP_OK;
    }
    const bool cut = (flags & MA_SCR_FLAG_TRUNCATED) != 0;
    if (cut) {
        s_truncated++;
    }
    const ma_agent_screen_handler_t h = s_handler;
    const uint32_t owner = ma_agent_voice_turn_of(ctx != NULL ? ctx->request_id : 0);
    const ma_arb_verdict_t v = h != NULL ? h(spec, owner, VERDICT_WAIT_MS) : MA_ARB_SCREEN_BUSY;
    free(spec);
    switch (v) {
    case MA_ARB_SCREEN_SHOWN:
        (void)put(output, output_size, "shown", cut);
        break;
    case MA_ARB_SCREEN_HELD:
        (void)put(output, output_size, "will show with your spoken answer", cut);
        break;
    case MA_ARB_SCREEN_BUSY:
    default:
        (void)put(output, output_size, "busy: something more important is on the screen", false);
        break;
    }
    return ESP_OK;
}

static const claw_cap_descriptor_t s_descriptors[] = {
    {
        .id = "screen_show",
        .name = "screen_show",
        .family = "screen",
        .description = "Show one screen on the device for a while: text, list, number, chart or home, with an "
                       "optional title and footer.",
        .kind = CLAW_CAP_KIND_CALLABLE,
        .cap_flags = CLAW_CAP_FLAG_CALLABLE_BY_LLM,
        .input_schema_json =
            "{\"type\":\"object\",\"properties\":{\"kind\":{\"type\":\"string\",\"enum\":[\"text\",\"list\","
            "\"number\",\"chart\",\"homie\"]},\"title\":{\"type\":\"string\"},\"footer\":{\"type\":\"string\"},"
            "\"seconds\":{\"type\":\"integer\",\"description\":\"10 to 300, default 60\"},\"text\":{\"type\":"
            "\"string\"},\"items\":{\"type\":\"array\",\"items\":{\"type\":\"object\",\"properties\":{\"label\":"
            "{\"type\":\"string\"},\"value\":{\"type\":\"string\"}}}},\"value\":{\"type\":\"number\"},\"min\":"
            "{\"type\":\"number\"},\"max\":{\"type\":\"number\"},\"unit\":{\"type\":\"string\"},\"label\":"
            "{\"type\":\"string\"},\"points\":{\"type\":\"array\",\"items\":{\"type\":\"number\"}},\"caption\":"
            "{\"type\":\"string\"}},\"required\":[\"kind\"]}",
        .execute = screen_show_execute,
    },
};

static const claw_cap_group_t s_group = {
    .group_id = MA_SCREEN_GROUP_ID,
    .descriptors = s_descriptors,
    .descriptor_count = sizeof(s_descriptors) / sizeof(s_descriptors[0]),
};

esp_err_t ma_agent_register_screen(const app_claw_config_t *config, const app_claw_storage_paths_t *paths)
{
    (void)config;
    (void)paths;
    esp_err_t err = ma_agent_install_policy(); /* the voice allow list is in place before the group exists */
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "policy: %s", esp_err_to_name(err));
        return err;
    }
    return claw_cap_group_exists(s_group.group_id) ? ESP_OK : claw_cap_register_group(&s_group);
}
