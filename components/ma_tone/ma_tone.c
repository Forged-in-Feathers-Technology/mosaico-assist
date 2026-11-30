/* ma_tone: see include/ma_tone.h. Links libm (sinf). */
#include "ma_tone.h"

#include <math.h>

#define PEAK 8191.0f      /* 0.25 of 32767, rounded down */
#define ATTACK_MS 8u
#define RELEASE_MS 16u
#define TWO_PI 6.28318530717958647692f

typedef struct {
    uint32_t hz;
    uint32_t ms;
    int triangle;
} note_t;

static const note_t k_listen[] = {{523, 70, 0}, {784, 90, 0}};
static const note_t k_end[] = {{784, 60, 0}, {523, 80, 0}};
static const note_t k_error[] = {{330, 240, 1}};
/* hz 0 is a silent gap */
static const note_t k_timer[] = {{880, 120, 0}, {0, 80, 0}, {880, 120, 0}, {0, 80, 0}, {880, 120, 0}};

static const note_t *notes_for(ma_tone_id_t id, size_t *count)
{
    switch (id) {
    case MA_TONE_LISTEN:
        *count = sizeof k_listen / sizeof k_listen[0];
        return k_listen;
    case MA_TONE_END:
        *count = sizeof k_end / sizeof k_end[0];
        return k_end;
    case MA_TONE_ERROR:
        *count = sizeof k_error / sizeof k_error[0];
        return k_error;
    case MA_TONE_TIMER:
        *count = sizeof k_timer / sizeof k_timer[0];
        return k_timer;
    }
    *count = 0;
    return NULL;
}

static size_t note_samples(const note_t *n, uint32_t rate)
{
    return (size_t)((uint64_t)n->ms * rate / 1000u);
}

size_t ma_tone_samples(ma_tone_id_t id, uint32_t rate)
{
    size_t count = 0;
    const note_t *notes = notes_for(id, &count);
    size_t total = 0;
    if (notes == NULL || rate == 0) {
        return 0;
    }
    for (size_t i = 0; i < count; i++) {
        total += note_samples(&notes[i], rate);
    }
    return total;
}

static int16_t to_s16(float v)
{
    return (int16_t)(v >= 0.0f ? v + 0.5f : v - 0.5f);
}

static void render_note(int16_t *out, const note_t *nt, uint32_t rate)
{
    const size_t n = note_samples(nt, rate);
    if (nt->hz == 0) {
        for (size_t i = 0; i < n; i++) {
            out[i] = 0;
        }
        return;
    }
    const float attack = (float)((uint64_t)ATTACK_MS * rate / 1000u);
    const float release = (float)((uint64_t)RELEASE_MS * rate / 1000u);
    for (size_t i = 0; i < n; i++) {
        float x;
        if (nt->triangle) {
            /* exact phase in integer arithmetic: t = (hz * i mod rate) / rate, 0 at the start */
            const float t = (float)(((uint64_t)nt->hz * i) % rate) / (float)rate;
            x = t < 0.25f ? 4.0f * t : (t < 0.75f ? 2.0f - 4.0f * t : 4.0f * t - 4.0f);
        } else {
            x = sinf(TWO_PI * (float)(((uint64_t)nt->hz * i) % rate) / (float)rate);
        }
        float env = 1.0f;
        if (attack > 0.0f && (float)i < attack) {
            env = (float)i / attack;  /* 0 on the first sample */
        }
        if (release > 0.0f && (float)(n - 1 - i) < release) {
            const float r = (float)(n - 1 - i) / release;  /* 0 on the last sample */
            if (r < env) {
                env = r;
            }
        }
        out[i] = to_s16(x * env * PEAK);
    }
}

size_t ma_tone_render(int16_t *out, size_t cap_samples, ma_tone_id_t id, uint32_t rate)
{
    size_t count = 0;
    const note_t *notes = notes_for(id, &count);
    const size_t need = ma_tone_samples(id, rate);
    if (out == NULL || notes == NULL || need == 0 || cap_samples < need) {
        return 0;
    }
    size_t pos = 0;
    for (size_t i = 0; i < count; i++) {
        render_note(out + pos, &notes[i], rate);
        pos += note_samples(&notes[i], rate);
    }
    return pos;
}
