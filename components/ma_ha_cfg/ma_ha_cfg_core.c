/* See ma_ha_cfg.h. Pure: no IDF call, no logging. Host test: tools/ci/test_ma_ha_web_host.py. */
#include <string.h>

#include "ma_ha_cfg.h"
#include "ma_ha_proto.h"

static void put(char *dst, size_t cap, const char *src)
{
    size_t n = strlen(src);
    if (n >= cap) {
        n = cap - 1;   /* callers validate the length; never overrun */
    }
    memcpy(dst, src, n);
    dst[n] = '\0';
}

ma_ha_cfg_effect_t ma_ha_cfg_core_apply(ma_ha_cfg_view_t *state, const ma_ha_cfg_update_t *u)
{
    ma_ha_cfg_effect_t fx = {0};
    if (state == NULL || u == NULL) {
        return fx;
    }
    const bool new_token = u->has_token && u->token[0] != '\0';
    if (!new_token &&
        ma_ha_token_must_clear(state->url_local, state->url_remote,
                               u->has_url_local ? u->url_local : NULL,
                               u->has_url_remote ? u->url_remote : NULL, false)) {
        fx.erase_token = true;
        state->token_set = false;
    }
    const ma_ha_cfg_view_t before = *state;   /* for connection_changed; erase_token is set above */
    if (u->has_url_local) {
        put(state->url_local, sizeof(state->url_local), u->url_local);
    }
    if (u->has_url_remote) {
        put(state->url_remote, sizeof(state->url_remote), u->url_remote);
    }
    if (u->has_active) {
        state->active = u->active == MA_HA_SLOT_REMOTE ? MA_HA_SLOT_REMOTE : MA_HA_SLOT_LOCAL;
    }
    if (new_token) {
        fx.set_token = true;
        state->token_set = true;
    }
    if (u->has_pipeline) {
        put(state->pipeline, sizeof(state->pipeline), u->pipeline);
    }
    if (u->has_eos) {
        state->eos = u->eos == MA_HA_EOS_QUICK ? MA_HA_EOS_QUICK : MA_HA_EOS_DEFAULT;
    }
    if (u->has_brain) {
        state->brain = ma_ha_brain_from_stored((unsigned char)u->brain);
    }
    if (u->has_brain_agent) {
        put(state->brain_agent, sizeof(state->brain_agent), u->brain_agent);
    }
    if (u->has_allow_locks) {
        state->allow_locks = u->allow_locks;
    }
    if (u->has_allow_alarm) {
        state->allow_alarm = u->allow_alarm;
    }
    if (u->has_allow_covers) {
        state->allow_covers = u->allow_covers;
    }
    if (u->has_allow_scripts) {
        state->allow_scripts = u->allow_scripts;
    }
    if (u->has_presence_mode) {
        const ma_ha_pres_mode_t mode = ma_ha_pres_mode_from_stored((unsigned char)u->presence_mode);
        fx.presence_changed = mode != state->presence_mode;
        state->presence_mode = mode;
    }
    fx.connection_changed = fx.erase_token || fx.set_token ||
        strcmp(before.url_local, state->url_local) != 0 ||
        strcmp(before.url_remote, state->url_remote) != 0 || before.active != state->active ||
        strcmp(before.pipeline, state->pipeline) != 0 || before.eos != state->eos;
    return fx;
}
