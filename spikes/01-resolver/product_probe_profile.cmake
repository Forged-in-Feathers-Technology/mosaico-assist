# ESP_MOSAICO_BUILD_PROFILE hook of the product CMakeLists.txt (loaded before component
# discovery): adds the probe component so the product's resolver run also sees esp-sr and
# human_face_detect. Used only by spikes/01-resolver/run_resolver.sh --product.
list(APPEND EXTRA_COMPONENT_DIRS "${CMAKE_CURRENT_LIST_DIR}/product_probe")
