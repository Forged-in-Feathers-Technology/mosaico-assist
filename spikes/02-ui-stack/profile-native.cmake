# Build profile of the 02-ui-stack spike, variant "native": GSP off and the vendor system UI off
# (the stack planned for the product: own screens through display_service). Same mechanism as
# profile.cmake, other override file.
set(_ma_ui_stack_overrides "${CMAKE_CURRENT_LIST_DIR}/sdkconfig.gsp-off-system-ui-off")
include("${CMAKE_CURRENT_LIST_DIR}/profile.cmake")
