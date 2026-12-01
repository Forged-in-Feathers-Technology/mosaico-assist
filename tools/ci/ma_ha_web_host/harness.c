/* Host harness for components/ma_ha_web (the pure JSON side) and the pure ma_ha_cfg mapping, driven by
 * tools/ci/test_ma_ha_web_host.py. Test data only.
 *
 *   get LOCAL REMOTE ACTIVE TOKEN_SET PIPELINE SENSITIVITY CAP [BRAIN AGENT LOCKS ALARM COVERS SCRIPTS [KEY_SET PROVIDER]]
 *        build_get from a view (- is empty; ACTIVE is local or remote); prints rc, then the body.
 *        The optional tail is the brain (auto, claw, ha, off or a stored byte), the agent and the
 *        four switches (0 or 1); without it the view is a fresh device (brain auto, all off). The last
 *        two are llm_key_set (0 or 1) and the provider; without them llm is NULL
 *   apply LOCAL REMOTE ACTIVE TOKEN_SET BODY
 *        the stored state (- is empty) after a POST BODY is parsed and ma_ha_cfg_core_apply runs:
 *        rc, local, remote, active, token_set, erase_token, set_token, changed (connection_changed)
 *   post                  stdin: one POST body per line -> rc, err_field, then the update fields
 *   brain STORED|-        ma_ha_brain_from_stored (- is a missing key) -> auto, claw, ha or off
 *   eos STORED|-          ma_ha_eos_from_stored (- is a missing key) -> default or quick
 *   error FIELD CAP       ma_ha_web_build_error (FIELD "-" means NULL) -> rc, then the body
 *   ctype VALUE|-         ma_ha_web_is_json_content_type (- is NULL) -> 1 or 0
 *   tpost                 stdin: one POST /api/ha/test body per line -> rc, err, url, token
 *   presmode STORED|-     ma_ha_pres_mode_from_stored (- is a missing key) -> off, on or ha
 *   Phase 4 settings: get and apply accept trailing "+key=value" arguments that set a field of
 *   the stored view (presence_mode=0..2, presence_clear_s, presence_occupied_entity, presence_control_entity,
 *   presence_pause=0|1, screen_dim_s, screen_off_s, satellite_entity; get also presence_state, satellite_state, satellite_discovered = the status provider's
 *   values, none given = no provider); a fresh view carries the Phase 4
 *   defaults; they are removed before the positional arguments are read.
 *   tresult STATE CAUSE OK ADMIN HTTP VER PREFERRED CAP [ID|NAME ...] [@ok] [@ID|NAME ...]
 *        ma_ha_web_build_test_result; STATE is idle, running or done, CAUSE a cause name. An
 *        entry that starts with @ is an agent; the bare entry @ok sets agents_ok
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

/* The status given by +presence_state= / +satellite_state= / +satellite_discovered= extras; NULL
 * (no provider) unless one is present. "-" is empty. */
static ma_ha_web_status_t g_status;
static bool g_have_status;

/* Apply one "key=value" extra to a stored view (test data). */
static void view_extra(ma_ha_cfg_view_t *view, const char *kv)
{
    if (strncmp(kv, "presence_mode=", 14) == 0) {
        view->presence_mode = ma_ha_pres_mode_from_stored((unsigned char)atoi(kv + 14));
    } else if (strncmp(kv, "presence_clear_s=", 17) == 0) {
        view->presence_clear_s = (unsigned short)atoi(kv + 17);
    } else if (strncmp(kv, "presence_occupied_entity=", 25) == 0) {
        snprintf(view->presence_occupied_entity, sizeof view->presence_occupied_entity, "%s", dash(kv + 25));
    } else if (strncmp(kv, "presence_control_entity=", 24) == 0) {
        snprintf(view->presence_control_entity, sizeof view->presence_control_entity, "%s", dash(kv + 24));
    } else if (strncmp(kv, "presence_pause=", 15) == 0) {
        view->presence_pause = ma_ha_pres_pause_from_stored((unsigned char)atoi(kv + 15));
    } else if (strncmp(kv, "screen_dim_s=", 13) == 0) {
        view->screen_dim_s = strtoul(kv + 13, NULL, 10);
    } else if (strncmp(kv, "screen_off_s=", 13) == 0) {
        view->screen_off_s = strtoul(kv + 13, NULL, 10);
    } else if (strncmp(kv, "presence_state=", 15) == 0) {
        g_have_status = true;
        snprintf(g_status.presence_state, sizeof g_status.presence_state, "%s", dash(kv + 15));
    } else if (strncmp(kv, "satellite_state=", 16) == 0) {
        g_have_status = true;
        snprintf(g_status.satellite_state, sizeof g_status.satellite_state, "%s", dash(kv + 16));
    } else if (strncmp(kv, "satellite_discovered=", 21) == 0) {
        g_have_status = true;
        snprintf(g_status.satellite_discovered, sizeof g_status.satellite_discovered, "%s", dash(kv + 21));
    } else if (strncmp(kv, "satellite_entity=", 17) == 0) {
        snprintf(view->satellite_entity, sizeof view->satellite_entity, "%s", dash(kv + 17));
    }
}

/* Take the "+key=value" arguments out of argv (after the command word), apply them to view and
 * return the new argc. */
static int take_extras(int argc, char **argv, ma_ha_cfg_view_t *view)
{
    int n = 0;
    for (int i = 0; i < argc; i++) {
        if (i >= 2 && argv[i][0] == '+' && strchr(argv[i], '=') != NULL) {
            view_extra(view, argv[i] + 1);
        } else {
            argv[n++] = argv[i];
        }
    }
    return n;
}

static int cmd_get(int argc, char **argv)
{
    ma_ha_cfg_view_t extras;
    memset(&extras, 0, sizeof extras);
    ma_ha_cfg_view_defaults(&extras);
    argc = take_extras(argc, argv, &extras);
    if (argc != 9 && argc != 15 && argc != 17) {
        return 2;
    }
    ma_ha_cfg_view_t view = extras;
    if (argc >= 15) {
        view.brain = ma_ha_brain_from_stored((unsigned char)(strcmp(argv[9], "claw") == 0 ? 1
                                             : strcmp(argv[9], "ha") == 0 ? 2
                                             : strcmp(argv[9], "off") == 0 ? 3 : 0));
        snprintf(view.brain_agent, sizeof view.brain_agent, "%s", dash(argv[10]));
        view.allow_locks = strcmp(argv[11], "1") == 0;
        view.allow_alarm = strcmp(argv[12], "1") == 0;
        view.allow_covers = strcmp(argv[13], "1") == 0;
        view.allow_scripts = strcmp(argv[14], "1") == 0;
    }
    snprintf(view.url_local, sizeof view.url_local, "%s", dash(argv[2]));
    snprintf(view.url_remote, sizeof view.url_remote, "%s", dash(argv[3]));
    view.active = strcmp(argv[4], "remote") == 0 ? MA_HA_SLOT_REMOTE : MA_HA_SLOT_LOCAL;
    view.token_set = strcmp(argv[5], "1") == 0;
    snprintf(view.pipeline, sizeof view.pipeline, "%s", dash(argv[6]));
    view.eos = strcmp(argv[7], "quick") == 0 ? MA_HA_EOS_QUICK : MA_HA_EOS_DEFAULT;
    size_t cap = (size_t)atoi(argv[8]);
    char *out = malloc(cap + 1);
    ma_ha_web_llm_t llm;
    memset(&llm, 0, sizeof llm);
    if (argc == 17) {
        llm.llm_key_set = strcmp(argv[15], "1") == 0;
        snprintf(llm.llm_provider, sizeof llm.llm_provider, "%s", dash(argv[16]));
    }
    int rc = ma_ha_web_build_get(&view, argc == 17 ? &llm : NULL, g_have_status ? &g_status : NULL, out, cap);
    printf("%d\t%s\n", rc, rc < 0 ? "" : out);
    free(out);
    return 0;
}

static int cmd_apply(int argc, char **argv)
{
    ma_ha_cfg_view_t view;
    memset(&view, 0, sizeof view);
    ma_ha_cfg_view_defaults(&view);
    argc = take_extras(argc, argv, &view);
    if (argc != 7 && argc != 8) {
        return 2;
    }
    snprintf(view.url_local, sizeof view.url_local, "%s", dash(argv[2]));
    snprintf(view.url_remote, sizeof view.url_remote, "%s", dash(argv[3]));
    view.active = strcmp(argv[4], "remote") == 0 ? MA_HA_SLOT_REMOTE : MA_HA_SLOT_LOCAL;
    view.token_set = strcmp(argv[5], "1") == 0;
    if (argc == 8) {   /* PRIOR: brain|agent|locks|alarm|covers|scripts, the stored view before the POST */
        char prior[160];
        snprintf(prior, sizeof prior, "%s", argv[7]);
        char *f[6] = {0};
        char *save = NULL;
        for (int i = 0; i < 6; i++) {
            f[i] = strtok_r(i == 0 ? prior : NULL, "|", &save);
            if (f[i] == NULL) {
                return 2;
            }
        }
        view.brain = strcmp(f[0], "claw") == 0 ? MA_HA_BRAIN_CLAW : strcmp(f[0], "ha") == 0
                     ? MA_HA_BRAIN_HA : strcmp(f[0], "off") == 0 ? MA_HA_BRAIN_OFF : MA_HA_BRAIN_AUTO;
        snprintf(view.brain_agent, sizeof view.brain_agent, "%s", dash(f[1]));
        view.allow_locks = f[2][0] == '1';
        view.allow_alarm = f[3][0] == '1';
        view.allow_covers = f[4][0] == '1';
        view.allow_scripts = f[5][0] == '1';
    }
    ma_ha_cfg_update_t u;
    const char *bad = NULL;
    int rc = ma_ha_web_parse_post(argv[6], strlen(argv[6]), &u, &bad);
    ma_ha_cfg_effect_t fx;
    memset(&fx, 0, sizeof fx);
    if (rc == 0 && (bad = ma_ha_web_check_update(&view, &u)) != NULL) {
        rc = MA_HA_WEB_ERR_FIELD;   /* the handler's cross check against the stored dim time */
    }
    if (rc == 0) {
        fx = ma_ha_cfg_core_apply(&view, &u);
    }
    printf("rc=%d\tlocal=%s\tremote=%s\tactive=%s\ttoken_set=%d\terase=%d\tset=%d\tchanged=%d"
           "\tbrain=%d\tagent=%s\tlocks=%d\talarm=%d\tcovers=%d\tscripts=%d"
           "\tpresence=%d\tpchanged=%d\tclear=%d\tocc=%s\tctl=%s\tpause=%d\tdim=%lu\toff=%lu\tsat=%s"
           "\techanged=%d\tschanged=%d\terr=%s\n", rc,
           view.url_local, view.url_remote, view.active == MA_HA_SLOT_REMOTE ? "remote" : "local",
           view.token_set, fx.erase_token, fx.set_token, fx.connection_changed, (int)view.brain,
           view.brain_agent, view.allow_locks, view.allow_alarm, view.allow_covers,
           view.allow_scripts, (int)view.presence_mode, fx.presence_changed, view.presence_clear_s,
           view.presence_occupied_entity, view.presence_control_entity, (int)view.presence_pause,
           view.screen_dim_s, view.screen_off_s, view.satellite_entity, fx.entities_changed,
           fx.screen_changed, bad ? bad : "");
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
               "pipeline=%d:%s\teos=%d:%d\tbrain=%d:%d\tagent=%d:%s\tlocks=%d:%d\talarm=%d:%d\t"
               "covers=%d:%d\tscripts=%d:%d\tpresence=%d:%d\tclear=%d:%d\tocc=%d:%s\tctl=%d:%s\t"
               "pause=%d:%d\tdim=%d:%lu\toff=%d:%lu\tsat=%d:%s\n", rc, bad ? bad : "", u.has_url_local, u.url_local,
               u.has_url_remote, u.url_remote, u.has_active, (int)u.active, u.has_token, u.token,
               u.has_pipeline, u.pipeline, u.has_eos, (int)u.eos, u.has_brain, (int)u.brain,
               u.has_brain_agent, u.brain_agent, u.has_allow_locks, u.allow_locks,
               u.has_allow_alarm, u.allow_alarm, u.has_allow_covers, u.allow_covers,
               u.has_allow_scripts, u.allow_scripts, u.has_presence_mode, (int)u.presence_mode, u.has_presence_clear_s,
               u.presence_clear_s, u.has_presence_occupied_entity, u.presence_occupied_entity,
               u.has_presence_control_entity, u.presence_control_entity, u.has_presence_pause,
               (int)u.presence_pause, u.has_screen_dim_s, u.screen_dim_s, u.has_screen_off_s,
               u.screen_off_s, u.has_satellite_entity, u.satellite_entity);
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

static int cmd_brain(int argc, char **argv)
{
    if (argc != 3) {
        return 2;
    }
    ma_ha_brain_t b = MA_HA_BRAIN_AUTO;
    if (strcmp(argv[2], "-") != 0) {
        b = ma_ha_brain_from_stored((unsigned char)atoi(argv[2]));
    }
    printf("%s\n", b == MA_HA_BRAIN_CLAW ? "claw" : b == MA_HA_BRAIN_HA ? "ha"
           : b == MA_HA_BRAIN_OFF ? "off" : "auto");
    return 0;
}

static int cmd_presmode(int argc, char **argv)
{
    if (argc != 3) {
        return 2;
    }
    ma_ha_pres_mode_t m = MA_HA_PRES_MODE_OFF;
    if (strcmp(argv[2], "-") != 0) {
        m = ma_ha_pres_mode_from_stored((unsigned char)atoi(argv[2]));
    }
    printf("%s\n", m == MA_HA_PRES_MODE_ON ? "on" : m == MA_HA_PRES_MODE_HA ? "ha" : "off");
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
    for (int i = 10; i < argc; i++) {
        if (strcmp(argv[i], "@ok") == 0) {
            r.agents_ok = true;
            continue;
        }
        if (argv[i][0] == '@') {
            char *abar = strchr(argv[i], '|');
            if (abar == NULL || r.agents.count >= MA_HA_AGENTS_MAX) {
                return 2;
            }
            *abar = '\0';
            snprintf(r.agents.agents[r.agents.count].id, sizeof r.agents.agents[0].id, "%s", argv[i] + 1);
            snprintf(r.agents.agents[r.agents.count].name, sizeof r.agents.agents[0].name, "%s", abar + 1);
            r.agents.count++;
            continue;
        }
        if (r.list.count >= MA_HA_PIPELINES_MAX) {
            return 2;
        }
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
    if (strcmp(argv[1], "brain") == 0) {
        return cmd_brain(argc, argv);
    }
    if (strcmp(argv[1], "presmode") == 0) {
        return cmd_presmode(argc, argv);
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
