/*
 * ma_voice_sink: where captured microphone frames go. Plan 02-10 implements the Home Assistant
 * WebSocket sink; Phase 4 implements the Wyoming sink behind the same shape. No IDF types.
 *
 * Calling order for one turn, all from the capture task: begin, write (0..n times), then either
 * end (normal end of audio) or cancel (turn cancelled, errored or the link is gone). begin and
 * the closing call are always paired; the sink must tolerate cancel without a matching begin.
 * Every function returns 0 on success and a negative value on failure. A failed write does not
 * end the turn by itself: the owner raises a pipeline error event.
 */
#pragma once

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct ma_voice_sink {
    const char *name;  /* short ASCII name for logs, e.g. "ha_ws" */
    void *ctx;         /* handed back to every call */
    int (*begin)(void *ctx, uint32_t turn_id, uint32_t sample_rate);
    int (*write)(void *ctx, const int16_t *pcm, size_t samples);  /* mono s16le at sample_rate */
    int (*end)(void *ctx);     /* send end of audio */
    int (*cancel)(void *ctx);  /* drop the stream without end of audio */
} ma_voice_sink_t;

#ifdef __cplusplus
}
#endif
