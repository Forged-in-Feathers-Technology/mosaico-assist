/*
 * ma_face_icons: the microphone icon from LVGL primitives (UI-SPEC "Interaction Contract": capsule
 * 16 x 28 radius 8, lv_arc cradle 28 x 28 with a 4 px stroke, stem 4 x 8, base 16 x 4, slash a 4 px
 * lv_line corner to corner). No image, no canvas, no transform.
 */
#include "ma_face_internal.h"

#define BOX 40
#define S(v, size) ((int32_t)((v) * (size) / BOX))

static lv_obj_t *plain(lv_obj_t *parent, int32_t x, int32_t y, int32_t w, int32_t h, int32_t r,
                       lv_color_t color)
{
    lv_obj_t *o = lv_obj_create(parent);
    if (o == NULL) {
        return NULL;
    }
    lv_obj_remove_style_all(o);
    lv_obj_remove_flag(o, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_pos(o, x, y);
    lv_obj_set_size(o, w, h);
    lv_obj_set_style_radius(o, r, 0);
    lv_obj_set_style_bg_color(o, color, 0);
    lv_obj_set_style_bg_opa(o, LV_OPA_COVER, 0);
    return o;
}

bool ma_face_icon_create(ma_face_icon_t *icon, lv_obj_t *parent, int32_t x, int32_t y,
                         int32_t size, uint32_t glyph_rgb, uint32_t slash_rgb,
                         uint32_t backdrop_rgb)
{
    if (icon == NULL || parent == NULL) {
        return false;
    }
    icon->size = size;
    icon->glyph = lv_color_hex(glyph_rgb);
    icon->slash_color = lv_color_hex(slash_rgb);
    icon->backdrop = lv_color_hex(backdrop_rgb);

    lv_obj_t *box = lv_obj_create(parent);
    if (box == NULL) {
        return false;
    }
    lv_obj_remove_style_all(box);
    lv_obj_remove_flag(box, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_pos(box, x, y);
    lv_obj_set_size(box, size, size);
    icon->box = box;

    /* capsule 16 x 28 at x 12, cradle 28 x 28 at x 6 (bottom half), stem 4 x 8, base 16 x 4 */
    icon->parts[0] = plain(box, S(12, size), 0, S(16, size), S(28, size), S(8, size), icon->glyph);

    lv_obj_t *arc = lv_arc_create(box);
    icon->parts[1] = arc;
    if (arc != NULL) {
        lv_obj_remove_flag(arc, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_set_pos(arc, S(6, size), 0);
        lv_obj_set_size(arc, S(28, size), S(28, size));
        lv_arc_set_bg_angles(arc, 0, 180);
        lv_arc_set_rotation(arc, 0);
        lv_obj_set_style_arc_width(arc, S(4, size), LV_PART_MAIN);
        lv_obj_set_style_arc_color(arc, icon->glyph, LV_PART_MAIN);
        lv_obj_set_style_arc_rounded(arc, false, LV_PART_MAIN);
        lv_obj_set_style_arc_opa(arc, LV_OPA_TRANSP, LV_PART_INDICATOR);
        lv_obj_set_style_bg_opa(arc, LV_OPA_TRANSP, LV_PART_KNOB);
        lv_obj_set_style_pad_all(arc, 0, LV_PART_KNOB);
    }
    icon->parts[2] = plain(box, S(18, size), S(28, size), S(4, size), S(8, size), 0, icon->glyph);
    icon->parts[3] = plain(box, S(12, size), S(36, size), S(16, size), S(4, size), 0, icon->glyph);

    icon->slash_pts[0] = (lv_point_precise_t){S(2, size), S(2, size)};
    icon->slash_pts[1] = (lv_point_precise_t){S(38, size), S(38, size)};
    lv_obj_t *slash = lv_line_create(box);
    icon->slash = slash;
    if (slash != NULL) {
        lv_obj_remove_flag(slash, LV_OBJ_FLAG_CLICKABLE);
        lv_line_set_points(slash, icon->slash_pts, 2);
        lv_obj_set_style_line_width(slash, 4, 0);
        lv_obj_set_style_line_color(slash, icon->slash_color, 0);
        lv_obj_set_style_line_rounded(slash, true, 0);
        lv_obj_add_flag(slash, LV_OBJ_FLAG_HIDDEN);
    }
    for (int i = 0; i < 4; i++) {
        if (icon->parts[i] == NULL) {
            return false;
        }
    }
    return slash != NULL;
}

void ma_face_icon_show_slash(ma_face_icon_t *icon, bool shown)
{
    if (icon == NULL || icon->slash == NULL) {
        return;
    }
    if (shown) {
        lv_obj_remove_flag(icon->slash, LV_OBJ_FLAG_HIDDEN);
    } else {
        lv_obj_add_flag(icon->slash, LV_OBJ_FLAG_HIDDEN);
    }
}

void ma_face_icon_set_level(ma_face_icon_t *icon, int32_t level)
{
    if (icon == NULL || icon->box == NULL) {
        return;
    }
    if (level < 0) {
        level = 0;
    } else if (level > 255) {
        level = 255;
    }
    lv_color_t g = lv_color_mix(icon->glyph, icon->backdrop, (uint8_t)level);
    lv_color_t s = lv_color_mix(icon->slash_color, icon->backdrop, (uint8_t)level);
    lv_obj_set_style_bg_color(icon->parts[0], g, 0);
    lv_obj_set_style_arc_color(icon->parts[1], g, LV_PART_MAIN);
    lv_obj_set_style_bg_color(icon->parts[2], g, 0);
    lv_obj_set_style_bg_color(icon->parts[3], g, 0);
    lv_obj_set_style_line_color(icon->slash, s, 0);
}
