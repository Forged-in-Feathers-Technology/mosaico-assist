/*
 * ma_reply: what a fallback brain's reply becomes before it is spoken, and what the next turn carries
 * of it. Pure C, no IDF header.
 *
 * D-06: a brain's reply is cut for the ear (HA intent speech is never passed through here).
 * D-07: the follow-up carry lives in RAM only, for a short window, and is never persisted or logged.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define MA_REPLY_CARRY_TEXT 300  /* request and answer are each kept to this many bytes */
#define MA_REPLY_CARRY_ID   64

/**
 * Remove the markdown marker characters `*`, `#` and backtick from `in`, then cut the result to at
 * most `cap_bytes` (and out_size - 1): at the last sentence end at or before the cap (`.`, `!`, `?`
 * followed by a space or the end; or the UTF-8 sequences for 。 ！ ？), else at the last space, else
 * at the last whole UTF-8 sequence. Trailing spaces are removed. Text at or under the cap is
 * returned unchanged apart from the markers. `out` is always NUL terminated. Returns the length.
 */
size_t ma_reply_trim(const char *in, size_t cap_bytes, char *out, size_t out_size);

typedef struct {
    char request[MA_REPLY_CARRY_TEXT];
    char answer[MA_REPLY_CARRY_TEXT];
    char conversation_id[MA_REPLY_CARRY_ID];
    char agent[MA_REPLY_CARRY_ID];   /* the agent the stored turn addressed ("" for a brain without one) */
    int brain;          /* which brain stored it (the caller's own numbering) */
    uint32_t until_ms;  /* the carry is valid while now_ms < until_ms (wrap-safe) */
    bool valid;
} ma_reply_carry_t;

/** Store one finished brain turn of `brain` addressed to `agent` (NULL or "" for a brain without an
 *  agent id). Texts longer than the buffers are cut at a UTF-8 boundary; a conversation id that does
 *  not fit is dropped (never cut); an agent id that does not fit leaves no carry at all (it could not
 *  be matched). NULL strings count as empty. */
void ma_reply_carry_store(ma_reply_carry_t *k, int brain, const char *agent, const char *request,
                          const char *answer, const char *conversation_id, uint32_t until_ms);

/** True when `k` holds a carry of `brain` addressed to exactly `agent` (NULL counts as "") that is
 *  still inside its window at `now_ms`. A Home Assistant conversation id belongs to the agent that
 *  returned it, so another agent never gets it (review WR-04). */
bool ma_reply_carry_valid(const ma_reply_carry_t *k, int brain, const char *agent, uint32_t now_ms);

/** `Earlier the user asked: <request> You answered: <answer> Now the user says: <new_text>` when `k`
 *  is non-NULL and valid-flagged (the caller checked ma_reply_carry_valid), else `new_text` alone.
 *  The new text is cut at a UTF-8 boundary if it does not fit. Returns the length written, or -1
 *  when `cap` is 0. */
int ma_reply_carry_compose(const ma_reply_carry_t *k, const char *new_text, char *out, size_t cap);

#ifdef __cplusplus
}
#endif
