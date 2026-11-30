/* Sleep stages (D-18, D-16). Pure C, see include/ma_screen_power.h for the contract. */
#include "ma_screen_power.h"

static bool asleep(ma_pwr_stage_t s)
{
    return s != MA_PWR_ACTIVE;
}

static void set_stage(ma_screen_power_t *p, ma_pwr_stage_t s)
{
    if (p->stage != s) {
        p->stage = s;
        p->changed = true;
    }
}

static ma_pwr_cfg_t normalise(ma_screen_power_t *p, ma_pwr_cfg_t cfg)
{
    if (cfg.off_after_ms != 0 && cfg.dim_after_ms != 0 && cfg.off_after_ms <= cfg.dim_after_ms) {
        p->invalid++;
        cfg.off_after_ms = 0;
    }
    return cfg;
}

void ma_screen_power_init(ma_screen_power_t *p, ma_pwr_cfg_t cfg, uint32_t now_ms)
{
    p->invalid = 0;
    p->cfg = normalise(p, cfg);
    p->stage = MA_PWR_ACTIVE;
    p->changed = false;
    p->busy = false;
    p->camera = false;
    p->ref_ms = now_ms;
}

void ma_screen_power_set_cfg(ma_screen_power_t *p, ma_pwr_cfg_t cfg)
{
    p->cfg = normalise(p, cfg);
}

static void wake_to_active(ma_screen_power_t *p, uint32_t now_ms)
{
    p->ref_ms = now_ms;
    set_stage(p, MA_PWR_ACTIVE);
}

void ma_screen_power_activity(ma_screen_power_t *p, uint32_t now_ms)
{
    wake_to_active(p, now_ms);
}

void ma_screen_power_hold(ma_screen_power_t *p, bool busy, uint32_t now_ms)
{
    if (busy == p->busy) {
        return;
    }
    p->busy = busy;
    if (busy) {
        set_stage(p, MA_PWR_ACTIVE);
    } else {
        p->ref_ms = now_ms; /* the count restarts at the release */
    }
}

void ma_screen_power_presence_clear(ma_screen_power_t *p, uint32_t now_ms)
{
    if ((int32_t)(now_ms - p->ref_ms) > 0) {
        p->ref_ms = now_ms; /* the later of the two; never wakes the panel */
    }
}

void ma_screen_power_camera(ma_screen_power_t *p, bool stream_open, uint32_t now_ms)
{
    (void)now_ms;
    p->camera = stream_open;
    if (stream_open && p->stage == MA_PWR_OFF) {
        set_stage(p, MA_PWR_DOT_ONLY);
    } else if (!stream_open && p->stage == MA_PWR_DOT_ONLY) {
        set_stage(p, MA_PWR_OFF);
    }
}

bool ma_screen_power_touch(ma_screen_power_t *p, uint32_t now_ms)
{
    const bool was_asleep = asleep(p->stage);
    wake_to_active(p, now_ms);
    return was_asleep;
}

void ma_screen_power_press(ma_screen_power_t *p, uint32_t now_ms)
{
    wake_to_active(p, now_ms);
}

void ma_screen_power_wake(ma_screen_power_t *p, uint32_t now_ms)
{
    if (asleep(p->stage)) {
        wake_to_active(p, now_ms);
    }
}

void ma_screen_power_tick(ma_screen_power_t *p, uint32_t now_ms)
{
    if (p->busy) {
        return;
    }
    if (p->stage == MA_PWR_OFF || p->stage == MA_PWR_DOT_ONLY) {
        set_stage(p, p->camera ? MA_PWR_DOT_ONLY : MA_PWR_OFF);
        return;
    }
    const int32_t d = (int32_t)(now_ms - p->ref_ms);
    const uint32_t elapsed = d < 0 ? 0u : (uint32_t)d;
    if (p->cfg.off_after_ms != 0 && elapsed >= p->cfg.off_after_ms) {
        set_stage(p, p->camera ? MA_PWR_DOT_ONLY : MA_PWR_OFF);
    } else if (p->cfg.dim_after_ms != 0 && elapsed >= p->cfg.dim_after_ms && p->stage == MA_PWR_ACTIVE) {
        set_stage(p, MA_PWR_DIM);
    }
}

bool ma_screen_power_take_stage(ma_screen_power_t *p, ma_pwr_stage_t *stage)
{
    const bool c = p->changed;
    p->changed = false;
    if (stage != NULL) {
        *stage = p->stage;
    }
    return c;
}

ma_pwr_stage_t ma_screen_power_stage(const ma_screen_power_t *p)
{
    return p->stage;
}

uint32_t ma_screen_power_invalid(const ma_screen_power_t *p)
{
    return p->invalid;
}
