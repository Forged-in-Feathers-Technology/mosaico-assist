/* ma_router: Phase 2 seam. See include/ma_router.h. */
#include "ma_router.h"

ma_route_t ma_router_route(const ma_router_input_t *in)
{
    (void)in;
    return MA_ROUTE_SPEAK_HA;
}
