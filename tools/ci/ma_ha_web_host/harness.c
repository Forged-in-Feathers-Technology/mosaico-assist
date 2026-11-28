/* Host harness for components/ma_ha_web (the pure JSON side), driven by
 * tools/ci/test_ma_ha_web_host.py. Test data only.
 *
 *   get URL TOKEN_SET PIPELINE SENSITIVITY CAP
 *        build_get from a view; prints rc, then the body
 *   post                  stdin: one POST body per line -> rc, err_field, then the update fields
 *   eos STORED|-          ma_ha_eos_from_stored (- is a missing key) -> default or quick
 *   error FIELD CAP       ma_ha_web_build_error (FIELD "-" means NULL) -> rc, then the body
 */
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ma_ha_web_json.h"

static int cmd_get(int argc, char **argv)
{
    if (argc != 7) {
        return 2;
    }
    ma_ha_cfg_view_t view;
    memset(&view, 0, sizeof view);
    snprintf(view.url, sizeof view.url, "%s", strcmp(argv[2], "-") ? argv[2] : "");
    view.token_set = strcmp(argv[3], "1") == 0;
    snprintf(view.pipeline, sizeof view.pipeline, "%s", strcmp(argv[4], "-") ? argv[4] : "");
    view.eos = strcmp(argv[5], "quick") == 0 ? MA_HA_EOS_QUICK : MA_HA_EOS_DEFAULT;
    size_t cap = (size_t)atoi(argv[6]);
    char *out = malloc(cap + 1);
    int rc = ma_ha_web_build_get(&view, out, cap);
    printf("%d\t%s\n", rc, rc < 0 ? "" : out);
    free(out);
    return 0;
}

static int cmd_post(void)
{
    char line[4096];
    while (fgets(line, sizeof line, stdin) != NULL) {
        size_t n = strlen(line);
        if (n > 0 && line[n - 1] == '\n') {
            line[--n] = '\0';
        }
        ma_ha_cfg_update_t u;
        const char *bad = NULL;
        int rc = ma_ha_web_parse_post(line, n, &u, &bad);
        printf("rc=%d\terr=%s\turl=%d:%s\ttoken=%d:%s\tpipeline=%d:%s\teos=%d:%d\n", rc,
               bad ? bad : "", u.has_url, u.url, u.has_token, u.token, u.has_pipeline,
               u.pipeline, u.has_eos, (int)u.eos);
    }
    return 0;
}

static int cmd_error(int argc, char **argv)
{
    if (argc != 4) {
        return 2;
    }
    size_t cap = (size_t)atoi(argv[3]);
    char *out = malloc(cap + 1);
    int rc = ma_ha_web_build_error(strcmp(argv[2], "-") ? argv[2] : NULL, out, cap);
    printf("%d\t%s\n", rc, rc < 0 ? "" : out);
    free(out);
    return 0;
}

static int cmd_eos(int argc, char **argv)
{
    if (argc != 3) {
        return 2;
    }
    ma_ha_eos_t e = MA_HA_EOS_DEFAULT;
    if (strcmp(argv[2], "-") != 0) {
        e = ma_ha_eos_from_stored((unsigned char)atoi(argv[2]));
    }
    printf("%s\n", e == MA_HA_EOS_QUICK ? "quick" : "default");
    return 0;
}

int main(int argc, char **argv)
{
    if (argc < 2) {
        return 2;
    }
    if (strcmp(argv[1], "get") == 0) {
        return cmd_get(argc, argv);
    }
    if (strcmp(argv[1], "post") == 0) {
        return cmd_post();
    }
    if (strcmp(argv[1], "eos") == 0) {
        return cmd_eos(argc, argv);
    }
    if (strcmp(argv[1], "error") == 0) {
        return cmd_error(argc, argv);
    }
    return 2;
}
