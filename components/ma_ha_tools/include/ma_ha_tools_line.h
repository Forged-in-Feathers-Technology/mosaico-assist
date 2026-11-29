/*
 * ma_ha_tools_line: the tool line the face shows for one call of the on-device agent (UI-03, D-08).
 * Pure: cJSON and libc only. The line is composed ONLY from the executed call, the gate verdict and
 * Home Assistant's result: the model's text is not an input, so the agent cannot write, forge,
 * reorder or suppress a line. A blocked or failed call always produces a line.
 *
 * Read lines ("name: state") are composed by the caller from the snapshot parser; this describes
 * control, blocked and failed calls. The strings are raw UTF-8: the face sanitises and truncates.
 */
#pragma once

#include <stdbool.h>

#include "ma_ha_tools_gate.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    MA_HA_LINE_READ = 0,
    MA_HA_LINE_CONTROL,
    MA_HA_LINE_BLOCKED,
    MA_HA_LINE_FAILED
} ma_ha_line_kind_t;

typedef struct {
    ma_ha_line_kind_t kind;
    char name[48];     /* UTF-8, cut on a code-point boundary */
    char outcome[24];  /* on, off, locked, unlocked, open, closed, done, blocked, failed */
} ma_ha_line_t;

/*
 * Describe one call. tool is the executed tool name, args_json the arguments as sent (or as asked
 * for when the gate refused), verdict the gate's answer, transport_ok whether the HTTP exchange
 * completed, result_json the tools/call result object (content[0].text holds the intent result;
 * the JSON-RPC envelope with a "result" member and a bare intent result are accepted too), or NULL.
 *
 *   BLOCKED, NO_SNAPSHOT                          kind blocked, outcome blocked
 *   NOT_LISTED, BAD_ARGS, transport failure, isError true, a result that is not JSON, an error
 *   response_type, or an intent result with no data.success entry     kind failed, outcome failed
 *   otherwise                                     kind control, the outcome from the intent and the
 *                                                 domain of data.success[0].id
 *
 * Name: data.success[0].name for one target, "{N} devices" for several, else the args name, area or
 * floor, else the intent part of the tool name. Returns false (out untouched) for a READ verdict or
 * a NULL out.
 */
bool ma_ha_line_describe(const char *tool, const char *args_json, ma_ha_gate_verdict_t verdict,
                         bool transport_ok, const char *result_json, ma_ha_line_t *out);

#ifdef __cplusplus
}
#endif
