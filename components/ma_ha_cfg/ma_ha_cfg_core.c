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

_Static_assert(MA_HA_CFG_ENTITY_CAP == MA_HA_ENTITY_ID_CAP, "entity id caps must agree");

void ma_ha_cfg_view_defaults(ma_ha_cfg_view_t *v)
{
    if (v == NULL) {
        return;
    }
    v->presence_mode = MA_HA_PRES_MODE_OFF;   /* D-19: never on by default */
    v->presence_clear_s = MA_HA_PRES_CLEAR_DEFAULT_S;
    put(v->presence_occupied_entity, sizeof(v->presence_occupied_entity), MA_HA_PRES_OCCUPIED_DEFAULT);
    put(v->presence_control_entity, sizeof(v->presence_control_entity), MA_HA_PRES_CONTROL_DEFAULT);
    v->presence_pause = MA_HA_PRES_PAUSE_STOP;
    v->screen_dim_s = MA_HA_SCREEN_DIM_DEFAULT_S;
    v->screen_off_s = MA_HA_SCREEN_OFF_DEFAULT_S;
    v->satellite_entity[0] = '\0';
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
    if (u->has_presence_clear_s) {
        const unsigned short clear_s = ma_ha_pres_clear_from_stored(u->presence_clear_s);
        fx.presence_changed = fx.presence_changed || clear_s != state->presence_clear_s;
        state->presence_clear_s = clear_s;
    }
    if (u->has_presence_pause) {
        const ma_ha_pres_pause_t pause = ma_ha_pres_pause_from_stored((unsigned char)u->presence_pause);
        fx.presence_changed = fx.presence_changed || pause != state->presence_pause;
        state->presence_pause = pause;
    }
    if (u->has_presence_occupied_entity) {
        fx.entities_changed = fx.entities_changed ||
            strcmp(state->presence_occupied_entity, u->presence_occupied_entity) != 0;
        put(state->presence_occupied_entity, sizeof(state->presence_occupied_entity),
            u->presence_occupied_entity);
    }
    if (u->has_presence_control_entity) {
        fx.entities_changed = fx.entities_changed ||
            strcmp(state->presence_control_entity, u->presence_control_entity) != 0;
        put(state->presence_control_entity, sizeof(state->presence_control_entity),
            u->presence_control_entity);
    }
    if (u->has_satellite_entity) {
        fx.entities_changed = fx.entities_changed ||
            strcmp(state->satellite_entity, u->satellite_entity) != 0;
        put(state->satellite_entity, sizeof(state->satellite_entity), u->satellite_entity);
    }
    if (u->has_screen_dim_s) {
        const unsigned long dim = ma_ha_screen_dim_from_stored(u->screen_dim_s);
        fx.screen_changed = fx.screen_changed || dim != state->screen_dim_s;
        state->screen_dim_s = dim;
    }
    if (u->has_screen_off_s) {
        const unsigned long off = ma_ha_screen_off_from_stored(u->screen_off_s);
        fx.screen_changed = fx.screen_changed || off != state->screen_off_s;
        state->screen_off_s = off;
    }
    fx.connection_changed = fx.erase_token || fx.set_token ||
        strcmp(before.url_local, state->url_local) != 0 ||
        strcmp(before.url_remote, state->url_remote) != 0 || before.active != state->active ||
        strcmp(before.pipeline, state->pipeline) != 0 || before.eos != state->eos;
    return fx;
}
