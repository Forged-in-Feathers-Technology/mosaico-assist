/*
 * ma_ha_web_status: the read-only presence and satellite status of GET /api/ha. Pure (no IDF
 * header beyond ma_ha_cfg.h) so ma_ha_web.h and the host-tested ma_ha_web_json.h share one type.
 */
#pragma once

#include "ma_ha_cfg.h"

#ifdef __cplusplus
extern "C" {
#endif

/* What the page shows about presence and the satellite (read-only, GET only). The component that
 * owns them fills it through the provider that ma_ha_web.h registers. Any value outside the closed
 * sets is written as "off" (never echoed); no camera data of any kind is part of it.
 *   presence_state:  off, wait, clear, occupied, nocam, error, ask, denied
 *   satellite_state: off, waiting, added
 *   satellite_discovered: the assist_satellite entity id the link found, or "" */
typedef struct {
    char presence_state[12];
    char satellite_state[12];
    char satellite_discovered[MA_HA_CFG_ENTITY_CAP];
} ma_ha_web_status_t;

#ifdef __cplusplus
}
#endif
