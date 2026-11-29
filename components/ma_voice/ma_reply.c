/* ma_reply: reply trim and follow-up carry. See include/ma_reply.h. */
#include "ma_reply.h"

#include <string.h>

static bool is_cont(unsigned char b)
{
    return (b & 0xC0) == 0x80;
}

/* Copy src into dst (cap bytes with the NUL), cut at a UTF-8 boundary. Returns the length. */
static size_t put(char *dst, size_t cap, const char *src)
{
    if (cap == 0) {
        return 0;
    }
    size_t n = src != NULL ? strlen(src) : 0;
    if (n >= cap) {
        n = cap - 1;
        while (n > 0 && is_cont((unsigned char)src[n])) {
            n--;
        }
    }
    if (n > 0) {
        memcpy(dst, src, n);
    }
    dst[n] = '\0';
    return n;
}

/* Length of the longest prefix of s[0..n) that ends on a whole UTF-8 sequence. */
static size_t whole_prefix(const char *s, size_t n)
{
    size_t j = n;
    while (j > 0 && is_cont((unsigned char)s[j - 1])) {
        j--;
    }
    if (j == 0) {
        return 0;
    }
    const unsigned char lead = (unsigned char)s[j - 1];
    const size_t want = lead >= 0xF0 ? 4 : lead >= 0xE0 ? 3 : lead >= 0xC0 ? 2 : 1;
    return (j - 1) + want <= n ? n : j - 1;
}

/* Does a sentence end start at s[i]? Returns its byte length (0 for none). */
static size_t sentence_end_at(const char *s, size_t i)
{
    const unsigned char c = (unsigned char)s[i];
    if ((c == '.' || c == '!' || c == '?') && (s[i + 1] == ' ' || s[i + 1] == '\0' || s[i + 1] == '\n')) {
        return 1;
    }
    if (c == 0xE3 && (unsigned char)s[i + 1] == 0x80 && (unsigned char)s[i + 2] == 0x82) {
        return 3;  /* 。 */
    }
    if (c == 0xEF && (unsigned char)s[i + 1] == 0xBC &&
        ((unsigned char)s[i + 2] == 0x81 || (unsigned char)s[i + 2] == 0x9F)) {
        return 3;  /* ！ ？ */
    }
    return 0;
}

size_t ma_reply_trim(const char *in, size_t cap_bytes, char *out, size_t out_size)
{
    if (out_size == 0) {
        return 0;
    }
    /* pass 1: drop the markdown markers, bounded by the output buffer */
    size_t n = 0;
    for (size_t i = 0; in != NULL && in[i] != '\0' && n + 1 < out_size; i++) {
        if (in[i] != '*' && in[i] != '#' && in[i] != '`') {
            out[n++] = in[i];
        }
    }
    out[n] = '\0';
    if (in != NULL && n + 1 >= out_size) {
        n = whole_prefix(out, n);  /* the buffer bound may have split the last sequence */
        out[n] = '\0';
    }
    size_t cap = cap_bytes < out_size - 1 ? cap_bytes : out_size - 1;
    if (n > cap) {
        size_t end = 0;
        for (size_t i = 0; i < cap; i++) {
            const size_t len = sentence_end_at(out, i);
            if (len > 0 && i + len <= cap) {
                end = i + len;
            }
        }
        if (end == 0) {
            for (size_t i = 1; i <= cap; i++) {
                if (out[i] == ' ') {
                    end = i;
                }
            }
        }
        if (end == 0) {
            end = cap;
            while (end > 0 && is_cont((unsigned char)out[end])) {
                end--;
            }
        }
        n = end;
        out[n] = '\0';
    }
    while (n > 0 && (out[n - 1] == ' ' || out[n - 1] == '\n' || out[n - 1] == '\t')) {
        out[--n] = '\0';
    }
    return n;
}

void ma_reply_carry_store(ma_reply_carry_t *k, int brain, const char *agent, const char *request,
                          const char *answer, const char *conversation_id, uint32_t until_ms)
{
    memset(k, 0, sizeof *k);
    if (agent != NULL && strlen(agent) >= sizeof k->agent) {
        return;  /* an agent id that does not fit cannot be matched: no carry */
    }
    put(k->agent, sizeof k->agent, agent);
    put(k->request, sizeof k->request, request);
    put(k->answer, sizeof k->answer, answer);
    if (conversation_id != NULL && strlen(conversation_id) < sizeof k->conversation_id) {
        put(k->conversation_id, sizeof k->conversation_id, conversation_id);  /* an id is never cut */
    }
    k->brain = brain;
    k->until_ms = until_ms;
    k->valid = true;
}

bool ma_reply_carry_valid(const ma_reply_carry_t *k, int brain, const char *agent, uint32_t now_ms)
{
    return k != NULL && k->valid && k->brain == brain && strcmp(k->agent, agent != NULL ? agent : "") == 0 &&
           (int32_t)(now_ms - k->until_ms) < 0;
}

int ma_reply_carry_compose(const ma_reply_carry_t *k, const char *new_text, char *out, size_t cap)
{
    if (cap == 0) {
        return -1;
    }
    size_t n = 0;
    out[0] = '\0';
    if (k != NULL && k->valid) {
        const char *parts[] = {"Earlier the user asked: ", k->request, " You answered: ", k->answer,
                               " Now the user says: "};
        for (size_t i = 0; i < sizeof parts / sizeof parts[0]; i++) {
            n += put(out + n, cap - n, parts[i]);
        }
    }
    n += put(out + n, cap - n, new_text);
    return (int)n;
}
