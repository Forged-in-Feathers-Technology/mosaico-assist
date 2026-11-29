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
    ma_ha_cfg_effect_t fx = {false, false};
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
    return fx;
}
