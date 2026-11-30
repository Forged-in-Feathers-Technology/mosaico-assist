/*
 * ma_screen_spec: the agent screen spec and its validator (UI-04, D-11), pure C apart from cJSON.
 *
 * The agent fills five fixed widgets (text, list, number, chart, homie); it never draws. No
 * colour, size, position or font field exists. Every string goes through the caller's sanitizer
 * (the device and the host test both pass ma_face_sanitize), so the caps count ASCII characters;
 * an over-cap string is cut to the cap with "..." at its end and MA_SCR_FLAG_TRUNCATED is set.
 *
 * Accepted input keys: kind, title, footer, seconds, text, items (array of {label, value}),
 * value, min, max, unit, label, points, caption. Any other top-level key rejects the spec, so
 * an injected style request cannot ride along.
 *
 * Empty widget data is accepted so the face can say so: a list with no items ("Nothing to
 * show"), a chart with fewer than 2 points ("No data") and a number without a numeric value
 * ("--"). A text kind with no text is rejected. A rejected spec returns -1 with a short English
 * error (at most MA_SCR_ERR_MAX characters) the agent can speak; `out` is then not usable.
 *
 * Numbers are formatted by C, never by the agent. ma_screen_fmt_number: round the value to one
 * decimal, half away from zero (21.55 and -3.25 give 21.6 and -3.3), print an integer when that
 * decimal is 0 (22.0 gives 22, 21.96 gives 22), never "-0". ma_screen_fmt_axis: at most 5
 * characters: the number format when it fits, else a rounded integer, else thousands (k),
 * millions (M), billions (G) or trillions (T) as an integer with the suffix (12345.6 gives
 * 12346, 123456 gives 123k). Both return the length written (0 with an empty string when the
 * result does not fit cap).
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    MA_SCR_TEXT = 0,
    MA_SCR_LIST,
    MA_SCR_NUMBER,
    MA_SCR_CHART,
    MA_SCR_HOMIE,
} ma_scr_kind_t;

#define MA_SCR_TITLE_MAX 28
#define MA_SCR_FOOTER_MAX 34
#define MA_SCR_TEXT_MAX 280
#define MA_SCR_LIST_ITEMS 6
#define MA_SCR_LIST_LABEL_MAX 20
#define MA_SCR_LIST_VALUE_MAX 8
#define MA_SCR_UNIT_MAX 6
#define MA_SCR_LABEL_MAX 28
#define MA_SCR_CHART_POINTS 24
#define MA_SCR_CAPTION_MAX 84
#define MA_SCR_SECONDS_DEFAULT 60
#define MA_SCR_SECONDS_MIN 10
#define MA_SCR_SECONDS_MAX 300
#define MA_SCR_ERR_MAX 60
#define MA_SCR_AXIS_MAX 5

#define MA_SCR_FLAG_TRUNCATED 1u

/* Strict UTF-8 in, bytes 0x20-0x7E out, NUL terminated, never more than cap bytes; returns the
 * bytes written before the NUL. Same contract as ma_face_sanitize. */
typedef size_t (*ma_screen_sanitize_fn)(const char *utf8, char *out, size_t cap);

typedef struct {
    char label[MA_SCR_LIST_LABEL_MAX + 1];
    char value[MA_SCR_LIST_VALUE_MAX + 1];
} ma_scr_item_t;

typedef struct {
    ma_scr_kind_t kind;
    char title[MA_SCR_TITLE_MAX + 1];
    char footer[MA_SCR_FOOTER_MAX + 1];
    uint32_t seconds; /* the time box, already 10..300 (60 when the agent gave none) */
    char text[MA_SCR_TEXT_MAX + 1];
    ma_scr_item_t items[MA_SCR_LIST_ITEMS];
    uint8_t n_items;
    double value;
    bool has_value;
    bool has_range; /* min and max both given and max > min */
    double min;
    double max;
    char unit[MA_SCR_UNIT_MAX + 1];
    char label[MA_SCR_LABEL_MAX + 1];
    double points[MA_SCR_CHART_POINTS];
    uint8_t n_points;
    char caption[MA_SCR_CAPTION_MAX + 1];
} ma_screen_spec_t;

/* Returns 0 and fills *out, or -1 and writes the error. flags and err may be NULL (err_cap 0). */
int ma_screen_spec_parse(const char *json, size_t len, ma_screen_sanitize_fn sanitize,
                         ma_screen_spec_t *out, uint32_t *flags, char *err, size_t err_cap);

size_t ma_screen_fmt_number(double v, char *out, size_t cap);
size_t ma_screen_fmt_axis(double v, char *out, size_t cap);

#ifdef __cplusplus
}
#endif
