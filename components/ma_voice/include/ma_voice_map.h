/*
 * ma_voice_map: the explicit translation from the turn core's enums to the face's ids (plan 03-09,
 * RESEARCH Pitfall 12). Pure C, no IDF header, host tested. Every value is a switch case: the face
 * ids 1..6 equal the first six voice errors by history only, and Phase 3 added six voice errors
 * after BUSY while face id 7 belongs to the link layer, so arithmetic or a cast is wrong.
 * Arguments and results are plain ints (ma_voice_error_t in, ma_face_error_t out, and so on) so
 * this header includes neither enum's header.
 */
#pragma once

#ifdef __cplusplus
extern "C" {
#endif

/* ma_voice_error_t -> ma_face_error_t. NONE gives 0; an unknown value gives the pipeline error. */
int ma_voice_map_error(int voice_error);

/* ma_voice_answerer_t -> ma_face_answerer_t. An unknown value gives NONE. */
int ma_voice_map_answerer(int voice_answerer);

/* ma_voice_tool_kind_t -> ma_face_tool_kind_t. An unknown value gives FAILED (the safe, red one). */
int ma_voice_map_tool_kind(int voice_tool_kind);

#ifdef __cplusplus
}
#endif
