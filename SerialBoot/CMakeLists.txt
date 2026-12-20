# Add this folder from a C project with add_subdirectory(path/to/SerialBoot serialboot).
# Linking just serialboot_app does not require the image key or vendor SDK.
set(bl_src "${CMAKE_CURRENT_LIST_DIR}/../Core/Src")
set(bl_inc "${CMAKE_CURRENT_LIST_DIR}/../Core/Inc")
add_library(serialboot_app STATIC bl_app.c "${bl_src}/aes.c" "${bl_src}/bl_siv.c")
target_include_directories(serialboot_app PUBLIC "${CMAKE_CURRENT_LIST_DIR}" PRIVATE "${bl_inc}")
target_compile_features(serialboot_app PUBLIC c_std_99)

# Build this target in the separate bootloader project. Provide bl_port.h hooks,
# BL_KEY_DIR and the board's address definitions on serialboot_core.
add_library(serialboot_core STATIC EXCLUDE_FROM_ALL
    "${bl_src}/aes.c" "${bl_src}/aes_ccm.c" "${bl_src}/bl_siv.c"
    "${bl_src}/bl_epoch.c" "${bl_src}/crc32.c" "${bl_src}/manage_memory.c"
    "${bl_src}/software_update.c" "${bl_src}/usart_functions.c")
target_include_directories(serialboot_core PUBLIC "${bl_inc}" "${CMAKE_CURRENT_LIST_DIR}")
if(BL_KEY_DIR)
    target_include_directories(serialboot_core BEFORE PRIVATE "${BL_KEY_DIR}")
endif()
target_compile_features(serialboot_core PUBLIC c_std_11)
target_compile_definitions(serialboot_core PUBLIC BL_EXTERNAL_PORT=1 CRC32_USE_HARDWARE=0)
