/* Host harness for components/ma_ha_web (the pure JSON side) and the pure ma_ha_cfg mapping, driven by
 * tools/ci/test_ma_ha_web_host.py. Test data only.
 *
 *   get LOCAL REMOTE ACTIVE TOKEN_SET PIPELINE SENSITIVITY CAP
 *        build_get from a view (- is empty; ACTIVE is local or remote); prints rc, then the body
 *   apply LOCAL REMOTE ACTIVE TOKEN_SET BODY
 *        the stored state (- is empty) after a POST BODY is parsed and ma_ha_cfg_core_apply runs:
 *        rc, local, remote, active, token_set, erase_token, set_token
 *   post                  stdin: one POST body per line -> rc, err_field, then the update fields
 *   eos STORED|-          ma_ha_eos_from_stored (- is a missing key) -> default or quick
 *   error FIELD CAP       ma_ha_web_build_error (FIELD "-" means NULL) -> rc, then the body
 *   ctype VALUE|-         ma_ha_web_is_json_content_type (- is NULL) -> 1 or 0
 *   tpost                 stdin: one POST /api/ha/test body per line -> rc, err, url, token
 *   tresult STATE CAUSE OK ADMIN HTTP VER PREFERRED CAP [ID|NAME ...]
 *        ma_ha_web_build_test_result; STATE is idle, running or done, CAUSE a cause name
 */
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ma_ha_web_json.h"

static const char *dash(const char *v)
{
    return strcmp(v, "-") ? v : "";
}

static int cmd_get(int argc, char **argv)
{
    if (argc != 9) {
        return 2;
    }
    ma_ha_cfg_view_t view;
    memset(&view, 0, sizeof view);
    snprintf(view.url_local, sizeof view.url_local, "%s", dash(argv[2]));
    snprintf(view.url_remote, sizeof view.url_remote, "%s", dash(argv[3]));
    view.active = strcmp(argv[4], "remote") == 0 ? MA_HA_SLOT_REMOTE : MA_HA_SLOT_LOCAL;
    view.token_set = strcmp(argv[5], "1") == 0;
    snprintf(view.pipeline, sizeof view.pipeline, "%s", dash(argv[6]));
    view.eos = strcmp(argv[7], "quick") == 0 ? MA_HA_EOS_QUICK : MA_HA_EOS_DEFAULT;
    size_t cap = (size_t)atoi(argv[8]);
    char *out = malloc(cap + 1);
    int rc = ma_ha_web_build_get(&view, out, cap);
    printf("%d\t%s\n", rc, rc < 0 ? "" : out);
    free(out);
    return 0;
}

static int cmd_apply(int argc, char **argv)
{
    if (argc != 7) {
        return 2;
    }
    ma_ha_cfg_view_t view;
    memset(&view, 0, sizeof view);
    snprintf(view.url_local, sizeof view.url_local, "%s", dash(argv[2]));
    snprintf(view.url_remote, sizeof view.url_remote, "%s", dash(argv[3]));
    view.active = strcmp(argv[4], "remote") == 0 ? MA_HA_SLOT_REMOTE : MA_HA_SLOT_LOCAL;
    view.token_set = strcmp(argv[5], "1") == 0;
    ma_ha_cfg_update_t u;
    const char *bad = NULL;
    int rc = ma_ha_web_parse_post(argv[6], strlen(argv[6]), &u, &bad);
    ma_ha_cfg_effect_t fx = {false, false};
    if (rc == 0) {
        fx = ma_ha_cfg_core_apply(&view, &u);
    }
    printf("rc=%d\tlocal=%s\tremote=%s\tactive=%s\ttoken_set=%d\terase=%d\tset=%d\n", rc,
           view.url_local, view.url_remote, view.active == MA_HA_SLOT_REMOTE ? "remote" : "local",
           view.token_set, fx.erase_token, fx.set_token);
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
        printf("rc=%d\terr=%s\tlocal=%d:%s\tremote=%d:%s\tactive=%d:%d\ttoken=%d:%s\t"
               "pipeline=%d:%s\teos=%d:%d\n", rc, bad ? bad : "", u.has_url_local, u.url_local,
               u.has_url_remote, u.url_remote, u.has_active, (int)u.active, u.has_token, u.token,
               u.has_pipeline, u.pipeline, u.has_eos, (int)u.eos);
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

static int cmd_tpost(void)
{
    char line[4096];
    while (fgets(line, sizeof line, stdin) != NULL) {
        size_t n = strlen(line);
        if (n > 0 && line[n - 1] == '\n') {
            line[--n] = '\0';
        }
        char url[MA_HA_CFG_URL_CAP];
        char token[MA_HA_CFG_TOKEN_CAP];
        const char *bad = NULL;
        int rc = ma_ha_web_parse_test_post(line, n, url, sizeof url, token, sizeof token, &bad);
        printf("rc=%d\terr=%s\turl=%s\ttoken=%s\n", rc, bad ? bad : "", url, token);
    }
    return 0;
}

static int cmd_tresult(int argc, char **argv)
{
    if (argc < 10) {
        return 2;
    }
    static ma_ha_test_result_t r;
    memset(&r, 0, sizeof r);
    r.state = strcmp(argv[2], "done") == 0 ? MA_HA_TEST_DONE
              : strcmp(argv[2], "running") == 0 ? MA_HA_TEST_RUNNING : MA_HA_TEST_IDLE;
    r.cause = MA_HA_CAUSE_COUNT;
    for (int c = 0; c < MA_HA_CAUSE_COUNT; c++) {
        if (strcmp(ma_ha_cause_name((ma_ha_cause_t)c), argv[3]) == 0) {
            r.cause = (ma_ha_cause_t)c;
        }
    }
    r.ok = atoi(argv[4]) != 0;
    r.admin = atoi(argv[5]) != 0;
    r.http_status = atoi(argv[6]);
    snprintf(r.ha_version, sizeof r.ha_version, "%s", strcmp(argv[7], "-") ? argv[7] : "");
    snprintf(r.list.preferred, sizeof r.list.preferred, "%s", strcmp(argv[8], "-") ? argv[8] : "");
    size_t cap = (size_t)atoi(argv[9]);
    for (int i = 10; i < argc && r.list.count < MA_HA_PIPELINES_MAX; i++) {
        char *bar = strchr(argv[i], '|');
        if (bar == NULL) {
            return 2;
        }
        *bar = '\0';
        snprintf(r.list.pipelines[r.list.count].id, sizeof r.list.pipelines[0].id, "%s", argv[i]);
        snprintf(r.list.pipelines[r.list.count].name, sizeof r.list.pipelines[0].name, "%s", bar + 1);
        r.list.count++;
    }
    char *out = malloc(cap + 1);
    int rc = ma_ha_web_build_test_result(&r, out, cap);
    printf("%d\t%s\n", rc, rc < 0 ? "" : out);
    free(out);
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
    if (strcmp(argv[1], "apply") == 0) {
        return cmd_apply(argc, argv);
    }
    if (strcmp(argv[1], "post") == 0) {
        return cmd_post();
    }
    if (strcmp(argv[1], "eos") == 0) {
        return cmd_eos(argc, argv);
    }
    if (strcmp(argv[1], "tpost") == 0) {
        return cmd_tpost();
    }
    if (strcmp(argv[1], "tresult") == 0) {
        return cmd_tresult(argc, argv);
    }
    if (strcmp(argv[1], "error") == 0) {
        return cmd_error(argc, argv);
    }
    if (strcmp(argv[1], "ctype") == 0 && argc == 3) {
        printf("%d\n", ma_ha_web_is_json_content_type(strcmp(argv[2], "-") ? argv[2] : NULL));
        return 0;
    }
    return 2;
}
