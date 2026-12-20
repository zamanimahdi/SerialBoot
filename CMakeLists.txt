# ------------------------------------------------------------------------------
# RS-485 bootloader for the STM32G030F6Px
#
# Build from the command line (or let the CMake Tools extension of VS Code do it):
#   python PC_Software/provision.py
#   cmake --preset Debug
#   cmake --build --preset Debug
#
# Output: build/<preset>/STM32G030F6Px.elf / .hex / .bin / .map
#
# The folder layout is the one of an STM32CubeIDE project (Core/, Drivers/,
# linker script in the root), so the same sources also build in STM32CubeIDE.
# ------------------------------------------------------------------------------

cmake_minimum_required(VERSION 3.22)

if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE "Debug")
endif()

# Used by the C/C++ extension of VS Code for IntelliSense
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

project(STM32G030F6Px LANGUAGES C ASM)

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS ON)

set(LINKER_SCRIPT "${CMAKE_SOURCE_DIR}/STM32G030F6PX_FLASH.ld")

# ------------------------------------------------------------------------------
# Sources: like STM32CubeIDE, every C file of Core/Src and of the driver folder
# is part of the build, so a new file only has to be put in the folder.
# ------------------------------------------------------------------------------
file(GLOB APP_SOURCES    CONFIGURE_DEPENDS "${CMAKE_SOURCE_DIR}/Core/Src/*.c")
file(GLOB DRIVER_SOURCES CONFIGURE_DEPENDS "${CMAKE_SOURCE_DIR}/Drivers/STM32G0xx_HAL_Driver/Src/*.c")

add_executable(${PROJECT_NAME}
  Core/Startup/startup_stm32g030f6px.s
  ${APP_SOURCES}
  ${DRIVER_SOURCES}
)

target_include_directories(${PROJECT_NAME} PRIVATE
  Core/Inc
  Drivers/STM32G0xx_HAL_Driver/Inc
  Drivers/CMSIS/Device/ST/STM32G0xx/Include
  Drivers/CMSIS/Include
)

# The same symbols as in the STM32CubeMX generated project
target_compile_definitions(${PROJECT_NAME} PRIVATE
  USE_FULL_LL_DRIVER
  STM32G030xx
  HSE_VALUE=8000000
  HSE_STARTUP_TIMEOUT=100
  LSE_STARTUP_TIMEOUT=5000
  LSE_VALUE=32768
  EXTERNAL_CLOCK_VALUE=12288000
  HSI_VALUE=16000000
  LSI_VALUE=32000
  VDD_VALUE=3300
  PREFETCH_ENABLE=1
  INSTRUCTION_CACHE_ENABLE=1
  DATA_CACHE_ENABLE=1
  $<$<CONFIG:Debug>:DEBUG>
)

# ------------------------------------------------------------------------------
# Optional overrides, used by the automated tests to build firmware variants:
#   -DBL_EXTRA_DEFINES="BL_BAUD=115200;BL_BOOT_WAIT_MS=200"
#       overrides values of Core/Inc/defines.h
#   -DBL_EXTRA_INCLUDE_DIRS="path/to/folder"
#       searched before Core/Inc, e.g. for an alternative aes_key.h
# ------------------------------------------------------------------------------
set(BL_EXTRA_DEFINES      "" CACHE STRING "Additional compile definitions (semicolon separated)")
set(BL_EXTRA_INCLUDE_DIRS "" CACHE STRING "Additional include folders, searched first (semicolon separated)")

set(BL_KEY_DIR "${CMAKE_CURRENT_SOURCE_DIR}/private" CACHE PATH "Private key headers")
add_subdirectory(SerialBoot)
target_include_directories(${PROJECT_NAME} PRIVATE SerialBoot)
if(NOT BL_EXTRA_INCLUDE_DIRS AND NOT "BL_TEST_LEGACY=1" IN_LIST BL_EXTRA_DEFINES)
  if(NOT EXISTS "${BL_KEY_DIR}/aes_key.h" OR NOT EXISTS "${BL_KEY_DIR}/link_key.h")
    message(FATAL_ERROR "Run py PC_Software/provision.py once or supply -DBL_KEY_DIR=...")
  endif()
  target_include_directories(${PROJECT_NAME} BEFORE PRIVATE "${BL_KEY_DIR}")
endif()

if(BL_EXTRA_DEFINES)
  target_compile_definitions(${PROJECT_NAME} PRIVATE ${BL_EXTRA_DEFINES})
endif()
if(BL_EXTRA_INCLUDE_DIRS)
  target_include_directories(${PROJECT_NAME} BEFORE PRIVATE ${BL_EXTRA_INCLUDE_DIRS})
endif()

# ------------------------------------------------------------------------------
# Linking
# ------------------------------------------------------------------------------
target_link_options(${PROJECT_NAME} PRIVATE
  -T${LINKER_SCRIPT}
  --specs=nano.specs                # small C library (newlib-nano)
  -Wl,--gc-sections                 # drop unused functions and data
  -Wl,-Map=${PROJECT_NAME}.map,--cref
  -Wl,--print-memory-usage
)

# binutils 2.39+ (GCC 12+) warns that the image has a segment that is both
# writable and executable; that is normal for a microcontroller.
if(CMAKE_C_COMPILER_VERSION VERSION_GREATER_EQUAL 12)
  target_link_options(${PROJECT_NAME} PRIVATE -Wl,--no-warn-rwx-segments)
endif()

# Link again when the linker script changes
set_target_properties(${PROJECT_NAME} PROPERTIES LINK_DEPENDS "${LINKER_SCRIPT}")

# ------------------------------------------------------------------------------
# Intel HEX and raw binary files for the programmer, and the size report
# ------------------------------------------------------------------------------
add_custom_command(TARGET ${PROJECT_NAME} POST_BUILD
  COMMAND ${CMAKE_OBJCOPY} -O ihex   $<TARGET_FILE:${PROJECT_NAME}> ${PROJECT_NAME}.hex
  COMMAND ${CMAKE_OBJCOPY} -O binary $<TARGET_FILE:${PROJECT_NAME}> ${PROJECT_NAME}.bin
  COMMAND ${CMAKE_SIZE} $<TARGET_FILE:${PROJECT_NAME}>
  WORKING_DIRECTORY ${CMAKE_CURRENT_BINARY_DIR}
  COMMENT "Creating ${PROJECT_NAME}.hex and ${PROJECT_NAME}.bin"
  VERBATIM
)

# A separate, linkable application. Only its link key is needed at runtime.
add_executable(serialboot_demo EXCLUDE_FROM_ALL
  examples/stm32g030/main.c SerialBoot/example_app.c
  Core/Startup/startup_stm32g030f6px.s
  Core/Src/system_stm32g0xx.c Core/Src/gpio.c Core/Src/usart.c Core/Src/board_clock.c
  Core/Src/syscalls.c Core/Src/sysmem.c
  ${DRIVER_SOURCES})
target_include_directories(serialboot_demo PRIVATE
  $<TARGET_PROPERTY:${PROJECT_NAME},INCLUDE_DIRECTORIES>)
target_compile_definitions(serialboot_demo PRIVATE
  $<TARGET_PROPERTY:${PROJECT_NAME},COMPILE_DEFINITIONS>)
target_link_libraries(serialboot_demo PRIVATE serialboot_app)
set(APP_LINKER "${CMAKE_CURRENT_SOURCE_DIR}/SerialBoot/STM32G030_APP.ld")
target_link_options(serialboot_demo PRIVATE -T${APP_LINKER} --specs=nano.specs
  -Wl,--gc-sections -Wl,-Map=serialboot_demo.map)
set_target_properties(serialboot_demo PROPERTIES LINK_DEPENDS "${APP_LINKER}")
add_custom_command(TARGET serialboot_demo POST_BUILD
  COMMAND ${CMAKE_OBJCOPY} -O binary $<TARGET_FILE:serialboot_demo> serialboot_demo.bin
  COMMAND ${CMAKE_OBJCOPY} -O ihex $<TARGET_FILE:serialboot_demo> serialboot_demo.hex
  COMMAND ${CMAKE_SIZE} $<TARGET_FILE:serialboot_demo> VERBATIM)
