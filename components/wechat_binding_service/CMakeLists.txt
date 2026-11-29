if(NOT CONFIG_APP_CLAW_MOSAIC_GSP_ENABLE)
    idf_component_register()
    return()
endif()

# Plan 03-10 (SAFE-01, D-17): with WeChat compiled out, build the no-op stub, which needs no
# cap_im_wechat and no claw_core. The real service is built only when WeChat is on.
if(NOT CONFIG_APP_CLAW_CAP_IM_WECHAT)
    idf_component_register(
        SRCS "wechat_binding_service_stub.c"
        INCLUDE_DIRS "include"
    )
    return()
endif()

idf_component_register(
    SRCS "wechat_binding_service.c"
    INCLUDE_DIRS "include"
    REQUIRES cap_im_platform
    PRIV_REQUIRES claw_core freertos
)
