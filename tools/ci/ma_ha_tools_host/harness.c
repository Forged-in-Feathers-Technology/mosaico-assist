/* Host harness for components/ma_ha_tools (the pure SAFE-02 gate and the tool-line describer), driven
 * by tools/ci/test_ma_ha_tools_host.py. Test data only.
 *
 *   gate TOOL ARGS LISTED SNAPSHOT BITS CAP
 *        ma_ha_gate_check. LISTED is a comma list of NAME:SLOT (SLOT 1 = the schema has a domain
 *        property, 0 = none; "-" is empty). SNAPSHOT is a comma list of domains ("-" is empty).
 *        BITS is four digits: locks, alarm, covers, scripts (1 = on). CAP is the out_args size.
 *        Prints: VERDICT <TAB> out_args <TAB> blocked_domain
 *   off_for DOMAIN BITS
 *        ma_ha_gate_switch_off_for: prints 1 or 0
 *   line TOOL ARGS VERDICT TRANSPORT RESULT
 *        ma_ha_line_describe. ARGS and RESULT "-" mean NULL; VERDICT is a gate verdict name;
 *        TRANSPORT is 1 or 0. Prints: rc (1 line written, 0 not) <TAB> kind <TAB> name <TAB> outcome
 *   snap_parse FILE
 *        ma_ha_snapshot_parse of the file's bytes. Prints: return <TAB> total <TAB> stored <TAB>
 *        domains (comma list, in first-seen order) <TAB> domains_overflow
 *   snap_format FILE CAP
 *        parse, then ma_ha_snapshot_format into CAP bytes. Prints the return value on the first
 *        line, then the formatted text byte for byte.
 *   snap_read ARGS FILE
 *        ma_ha_snapshot_read_line (ARGS "-" means NULL). Prints: rc <TAB> kind <TAB> name <TAB> outcome
 */
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ma_ha_tools_gate.h"
#include "ma_ha_tools_line.h"
#include "ma_ha_tools_snapshot.h"

#define MAX_ITEMS 64

static const char *verdict_name(ma_ha_gate_verdict_t v)
{
    switch (v) {
    case MA_HA_GATE_OK: return "OK";
    case MA_HA_GATE_READ: return "READ";
    case MA_HA_GATE_BLOCKED: return "BLOCKED";
    case MA_HA_GATE_NOT_LISTED: return "NOT_LISTED";
    case MA_HA_GATE_BAD_ARGS: return "BAD_ARGS";
    case MA_HA_GATE_NO_SNAPSHOT: return "NO_SNAPSHOT";
    }
    return "?";
}

/* Split a copy of list at commas into items; "-" is an empty list. */
static size_t split(char *list, char **items)
{
    size_t n = 0;
    if (strcmp(list, "-") == 0 || list[0] == '\0') {
        return 0;
    }
    for (char *p = strtok(list, ","); p != NULL && n < MAX_ITEMS; p = strtok(NULL, ",")) {
        items[n++] = p;
    }
    return n;
}

static int cmd_gate(int argc, char **argv)
{
    if (argc != 8) {
        return 2;
    }
    char *listed_items[MAX_ITEMS];
    ma_ha_gate_tool_t listed[MAX_ITEMS];
    char *listed_copy = strdup(argv[4]);
    size_t n_listed = split(listed_copy, listed_items);
    for (size_t i = 0; i < n_listed; ++i) {
        char *colon = strrchr(listed_items[i], ':');
        listed[i].has_domain = colon != NULL && colon[1] == '1';
        if (colon != NULL) {
            *colon = '\0';
        }
        listed[i].name = listed_items[i];
    }
    char *snap_items[MAX_ITEMS];
    char *snap_copy = strdup(argv[5]);
    size_t n_snap = split(snap_copy, snap_items);
    ma_ha_gate_flags_t flags = {argv[6][0] == '1', argv[6][1] == '1', argv[6][2] == '1', argv[6][3] == '1'};
    size_t cap = (size_t)strtoul(argv[7], NULL, 10);
    char *out = malloc(cap + 1);
    char bd[64];
    out[0] = 'x';
    bd[0] = 'x';
    ma_ha_gate_verdict_t v = ma_ha_gate_check(argv[2], argv[3], listed, n_listed,
                                              (const char *const *)snap_items, n_snap, &flags, out, cap,
                                              bd, sizeof bd);
    printf("%s\t%s\t%s\n", verdict_name(v), out, bd);
    free(out);
    free(listed_copy);
    free(snap_copy);
    return 0;
}

static int cmd_line(int argc, char **argv)
{
    static const char *const names[] = {"OK", "READ", "BLOCKED", "NOT_LISTED", "BAD_ARGS", "NO_SNAPSHOT"};
    static const char *const kinds[] = {"read", "control", "blocked", "failed"};
    if (argc != 7) {
        return 2;
    }
    int v = -1;
    for (size_t i = 0; i < sizeof names / sizeof names[0]; ++i) {
        if (strcmp(argv[4], names[i]) == 0) {
            v = (int)i;
        }
    }
    if (v < 0) {
        return 2;
    }
    ma_ha_line_t line;
    memset(&line, 0x5a, sizeof line);
    const bool rc = ma_ha_line_describe(argv[2], strcmp(argv[3], "-") ? argv[3] : NULL, (ma_ha_gate_verdict_t)v,
                                        strcmp(argv[5], "1") == 0, strcmp(argv[6], "-") ? argv[6] : NULL, &line);
    if (!rc) {
        printf("0\t\t\t\n");
    } else {
        printf("1\t%s\t%s\t%s\n", kinds[line.kind], line.name, line.outcome);
    }
    return 0;
}

static int cmd_off_for(int argc, char **argv)
{
    if (argc != 4) {
        return 2;
    }
    ma_ha_gate_flags_t flags = {argv[3][0] == '1', argv[3][1] == '1', argv[3][2] == '1', argv[3][3] == '1'};
    printf("%d\n", ma_ha_gate_switch_off_for(argv[2], &flags) ? 1 : 0);
    return 0;
}

static char *slurp(const char *path, size_t *len)
{
    FILE *f = fopen(path, "rb");
    if (f == NULL) {
        return NULL;
    }
    size_t cap = 1 << 16;
    size_t n = 0;
    char *buf = malloc(cap + 1);
    size_t got;
    while ((got = fread(buf + n, 1, cap - n, f)) > 0) {
        n += got;
        if (n == cap) {
            cap *= 2;
            buf = realloc(buf, cap + 1);
        }
    }
    fclose(f);
    buf[n] = '\0';
    *len = n;
    return buf;
}

static int cmd_snap_parse(int argc, char **argv, bool format)
{
    if (argc != (format ? 4 : 3)) {
        return 2;
    }
    size_t len = 0;
    char *text = slurp(argv[2], &len);
    if (text == NULL) {
        return 2;
    }
    ma_ha_snapshot_t *s = calloc(1, sizeof(*s));
    const int rc = ma_ha_snapshot_parse(text, len, s);
    if (format) {
        const size_t cap = (size_t)strtoul(argv[3], NULL, 10);
        char *out = malloc(cap + 8);
        memset(out, 'Z', cap + 7);
        out[cap + 7] = '\0';
        const int n = ma_ha_snapshot_format(s, out, cap);
        printf("%d\n", n);
        if (n >= 0) {
            fwrite(out, 1, strlen(out), stdout);
        }
        free(out);
    } else {
        const char *dom[MA_HA_SNAP_MAX_DOMAINS];
        const size_t nd = ma_ha_snapshot_domains(s, dom, MA_HA_SNAP_MAX_DOMAINS);
        printf("%d\t%zu\t%zu\t", rc, s->total, s->count);
        for (size_t i = 0; i < nd; ++i) {
            printf("%s%s", i ? "," : "", dom[i]);
        }
        printf("\t%d\n", s->domains_overflow ? 1 : 0);
    }
    free(s);
    free(text);
    return 0;
}

static int cmd_snap_read(int argc, char **argv)
{
    static const char *const kinds[] = {"read", "control", "blocked", "failed"};
    if (argc != 4) {
        return 2;
    }
    size_t len = 0;
    char *text = slurp(argv[3], &len);
    if (text == NULL) {
        return 2;
    }
    ma_ha_line_t line;
    memset(&line, 0x5a, sizeof line);
    const bool rc = ma_ha_snapshot_read_line(strcmp(argv[2], "-") ? argv[2] : NULL, text, &line);
    if (!rc) {
        printf("0\t\t\t\n");
    } else {
        printf("1\t%s\t%s\t%s\n", kinds[line.kind], line.name, line.outcome);
    }
    free(text);
    return 0;
}

int main(int argc, char **argv)
{
    if (argc >= 2 && strcmp(argv[1], "snap_parse") == 0) {
        return cmd_snap_parse(argc, argv, false);
    }
    if (argc >= 2 && strcmp(argv[1], "snap_format") == 0) {
        return cmd_snap_parse(argc, argv, true);
    }
    if (argc >= 2 && strcmp(argv[1], "snap_read") == 0) {
        return cmd_snap_read(argc, argv);
    }
    if (argc >= 2 && strcmp(argv[1], "line") == 0) {
        return cmd_line(argc, argv);
    }
    if (argc >= 2 && strcmp(argv[1], "off_for") == 0) {
        return cmd_off_for(argc, argv);
    }
    if (argc >= 2 && strcmp(argv[1], "gate") == 0) {
        return cmd_gate(argc, argv);
    }
    return 2;
}
