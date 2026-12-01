/*
 * ma_ha_link_sat: the part of the link's public surface that touches no core type (plan 04-15).
 *
 * ma_ha_link.h includes ma_ha_link_core.h, whose MA_LINK_* enumerators clash with ma_face_model.h's,
 * so no file that sees the face may include it (main.c, the presence glue, the hub). These four calls
 * need nothing from the core, so they live here and ma_ha_link.h includes this header too. Every one
 * is safe from any task and safe before ma_ha_link_start (the value is kept and applied at start).
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

/* The device's Wyoming name ("Mosaico Assist XXXX"): the satellite discovery template looks this
 * device up by it (D-22). Outside ^[A-Za-z0-9 _-]{1,32}$ it is ignored and nothing is discovered. */
void ma_ha_link_set_satellite_name(const char *name);

/* Copy the assist_satellite entity id the link discovered into out. False (out "") when none was
 * found (HA has not adopted the satellite yet, or discovery is unavailable) or it does not fit. */
bool ma_ha_link_satellite_discovered(char *out, size_t cap);

/* PRES-02: the room is occupied or not. The latest state wins and is sent to the configured
 * occupancy helper while the link is UP, and again after every reconnect. */
void ma_ha_link_set_occupancy(bool occupied);

/* D-20: the camera switch entity's state, as on (the state is exactly "on") or off (anything else:
 * off, unavailable, unknown). Called on the link task: fn must only post and return. NULL clears.
 * With no hook registered the state is dropped. */
void ma_ha_link_set_control_hook(void (*fn)(bool on, void *ctx), void *ctx);

#ifdef __cplusplus
}
#endif
