/* ma_router: the routing decision. See include/ma_router.h. */
#include "ma_router.h"

#include <string.h>

static bool usable_agent(const char *id)
{
    return id != NULL && id[0] != '\0' && strcmp(id, MA_ROUTER_BUILTIN_AGENT) != 0;
}

static ma_route_decision_t speak(void)
{
    ma_route_decision_t d = {.route = MA_ROUTE_SPEAK_HA, .agent_id = NULL, .fail = MA_ROUTE_FAIL_NONE};
    return d;
}

static ma_route_decision_t fail(ma_route_fail_t why)
{
    ma_route_decision_t d = {.route = MA_ROUTE_FAIL, .agent_id = NULL, .fail = why};
    return d;
}

static ma_route_decision_t ha_ai(const char *id)
{
    if (!usable_agent(id)) {
        return fail(MA_ROUTE_FAIL_NO_BRAIN);  /* never the built-in agent: it is the one that missed */
    }
    ma_route_decision_t d = {.route = MA_ROUTE_HANDOFF_HA_AI, .agent_id = id, .fail = MA_ROUTE_FAIL_NONE};
    return d;
}

static ma_route_decision_t route_miss(const ma_router_cfg_t *cfg)
{
    if (cfg == NULL) {
        return fail(MA_ROUTE_FAIL_NO_BRAIN);
    }
    switch (cfg->brain) {
    case MA_BRAIN_CLAW:
        if (cfg->claw_ready) {
            ma_route_decision_t d = {.route = MA_ROUTE_HANDOFF_CLAW, .agent_id = NULL, .fail = MA_ROUTE_FAIL_NONE};
            return d;
        }
        return fail(MA_ROUTE_FAIL_NO_KEY);
    case MA_BRAIN_HA:
        /* no agent chosen means the first agent HA lists (WR-03); a chosen one is never replaced */
        return ha_ai(cfg->ha_agent_id != NULL && cfg->ha_agent_id[0] != '\0' ? cfg->ha_agent_id
                                                                              : cfg->first_agent_id);
    case MA_BRAIN_AUTO:
        return ha_ai(cfg->auto_agent_id);
    case MA_BRAIN_OFF:
    default:
        return fail(MA_ROUTE_FAIL_NO_BRAIN);
    }
}

ma_route_decision_t ma_router_route(const ma_router_input_t *in, const ma_router_cfg_t *cfg)
{
    /* D-01 (amended 2026-11-29): exact, case-sensitive compare of the two structured fields; the
     * speech is never read. */
    if (in == NULL || in->response_type == NULL || in->code == NULL || strcmp(in->response_type, "error") != 0) {
        return speak();
    }
    if (strcmp(in->code, "no_intent_match") == 0) {
        return route_miss(cfg);
    }
    if (strcmp(in->code, "no_valid_targets") == 0) {
        /* HA read the sentence as a device query and found no such device. Its patterns catch general
         * questions ("tell me a fun fact about owls"), so a brain gets the turn; with no brain able to
         * answer, HA's own sentence is still the best reply and is spoken. */
        ma_route_decision_t d = route_miss(cfg);
        return d.route == MA_ROUTE_FAIL ? speak() : d;
    }
    return speak();
}
