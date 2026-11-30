/*
 * Host harness for components/ma_tone, driven by tools/ci/test_ma_tone_host.py.
 *
 *   harness samples ID RATE        prints ma_tone_samples
 *   harness render ID RATE CAP     renders into a CAP-sample buffer between canaries and prints
 *                                  "ret=<n> canary=<ok|broken>" then the n samples, space separated
 * ID is 0 listen, 1 end, 2 error, 3 timer. Test data only.
 */
#include <stdio.h>
#include <stdlib.h>

#include "ma_tone.h"

int main(int argc, char **argv)
{
    if (argc >= 4 && argv[1][0] == 's') {
        printf("%zu\n", ma_tone_samples((ma_tone_id_t)atoi(argv[2]), (uint32_t)atoi(argv[3])));
        return 0;
    }
    if (argc >= 5 && argv[1][0] == 'r') {
        const size_t cap = (size_t)atoi(argv[4]);
        const size_t guard = 16;
        int16_t *buf = malloc((cap + 2 * guard) * sizeof *buf);
        if (buf == NULL) {
            return 2;
        }
        for (size_t i = 0; i < cap + 2 * guard; i++) {
            buf[i] = 0x5A5A;
        }
        const size_t n = ma_tone_render(buf + guard, cap, (ma_tone_id_t)atoi(argv[2]), (uint32_t)atoi(argv[3]));
        int ok = 1;
        for (size_t i = 0; i < guard; i++) {
            ok &= buf[i] == 0x5A5A && buf[guard + cap + i] == 0x5A5A;
        }
        if (n == 0) {
            for (size_t i = 0; i < cap; i++) {
                ok &= buf[guard + i] == 0x5A5A;  /* nothing written at all */
            }
        }
        printf("ret=%zu canary=%s\n", n, ok ? "ok" : "broken");
        for (size_t i = 0; i < n; i++) {
            printf("%d%c", buf[guard + i], i + 1 == n ? '\n' : ' ');
        }
        free(buf);
        return 0;
    }
    return 2;
}
