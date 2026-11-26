/* Host harness for spikes/04-mcp/app/main/mcp_policy.c, driven by test_mcp_policy_host.py.
 *   harness check ALLOW TOOL HELPER [LISTED...]   prints the verdict number
 *   harness args HELPER                           prints the arguments object or "refused"
 * Test data only. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "mcp_policy.h"

int main(int argc, char **argv)
{
    if (argc >= 5 && strcmp(argv[1], "check") == 0) {
        const char *tool = strcmp(argv[3], "@null") == 0 ? NULL : argv[3];
        printf("%d\n", (int)mcp_policy_check_call(strcmp(argv[2], "1") == 0, tool, (const char *const *)(argv + 5),
                                                  (size_t)(argc - 5), argv[4]));
        return 0;
    }
    if (argc == 3 && strcmp(argv[1], "args") == 0) {
        char out[200];
        puts(mcp_policy_call_args(out, sizeof out, argv[2]) ? out : "refused");
        return 0;
    }
    return 2;
}
