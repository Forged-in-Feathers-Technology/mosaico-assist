/* Host harness for spikes/05-wyoming/app/main/wyoming_proto.c, driven by test_wyoming_proto_host.py.
 *   harness header LINE            prints "status kind type data_length payload_length"
 *   harness reply LINE [DATA]      prints the reply bytes as they would be sent
 * Test data only. */
#include <stdio.h>
#include <string.h>

#include "wyoming_proto.h"

int main(int argc, char **argv)
{
    if (argc < 3) {
        return 2;
    }
    wyo_header_t h;
    const wyo_status_t st = wyoming_handle_line(argv[2], strlen(argv[2]), &h);
    if (strcmp(argv[1], "header") == 0) {
        printf("%d %d %s %u %u\n", (int)st, (int)h.kind, h.type, (unsigned)h.data_length, (unsigned)h.payload_length);
        return 0;
    }
    if (strcmp(argv[1], "reply") == 0 && st == WYO_OK) {
        char out[WYO_REPLY_MAX];
        const char *data = argc > 3 ? argv[3] : NULL;
        const size_t n = wyoming_reply(&h, data, data ? strlen(data) : 0, out, sizeof out);
        fwrite(out, 1, n, stdout);
        return 0;
    }
    return 2;
}
