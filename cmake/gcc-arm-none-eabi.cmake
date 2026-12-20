# ------------------------------------------------------------------------------
# CMake toolchain file: GNU Arm Embedded toolchain (arm-none-eabi-gcc) for the
# Cortex-M0+ core of the STM32G030.
#
# The tools are taken from the PATH. To use a toolchain that is not on the
# PATH, set the environment variable ARM_GCC_PATH to its "bin" folder, e.g. the
# one that comes with STM32CubeIDE:
# ------------------------------------------------------------------------------

set(CMAKE_SYSTEM_NAME      Generic)
set(CMAKE_SYSTEM_PROCESSOR arm)

set(TOOLCHAIN_PREFIX arm-none-eabi-)
set(TOOLCHAIN_SUFFIX "")

if(DEFINED ENV{ARM_GCC_PATH} AND NOT "$ENV{ARM_GCC_PATH}" STREQUAL "")
  file(TO_CMAKE_PATH "$ENV{ARM_GCC_PATH}" ARM_GCC_PATH)
  set(TOOLCHAIN_PREFIX "${ARM_GCC_PATH}/arm-none-eabi-")
  if(CMAKE_HOST_WIN32)
    set(TOOLCHAIN_SUFFIX ".exe")
  endif()
endif()

set(CMAKE_C_COMPILER   ${TOOLCHAIN_PREFIX}gcc${TOOLCHAIN_SUFFIX})
set(CMAKE_ASM_COMPILER ${CMAKE_C_COMPILER})
set(CMAKE_OBJCOPY      ${TOOLCHAIN_PREFIX}objcopy${TOOLCHAIN_SUFFIX})
set(CMAKE_SIZE         ${TOOLCHAIN_PREFIX}size${TOOLCHAIN_SUFFIX})

set(CMAKE_EXECUTABLE_SUFFIX_C   ".elf")
set(CMAKE_EXECUTABLE_SUFFIX_ASM ".elf")

# A bare-metal program cannot be linked without the linker script of the
# project, so CMake checks the compiler by building a static library instead.
set(CMAKE_TRY_COMPILE_TARGET_TYPE STATIC_LIBRARY)

# Core specific flags, used for compiling, assembling and linking
set(TARGET_FLAGS "-mcpu=cortex-m0plus -mthumb")

# -ffunction-sections / -fdata-sections put every function and variable in its
# own section, so the linker (--gc-sections) can drop what is not used.
set(CMAKE_C_FLAGS_INIT          "${TARGET_FLAGS} -Wall -Wextra -fdata-sections -ffunction-sections")
set(CMAKE_ASM_FLAGS_INIT        "${TARGET_FLAGS} -x assembler-with-cpp")
set(CMAKE_EXE_LINKER_FLAGS_INIT "${TARGET_FLAGS}")

# Both configurations are optimised for size: the bootloader has to fit in the
# 10 KB before the replay journal. They only differ in the debug information.
set(CMAKE_C_FLAGS_DEBUG   "-Os -g3" CACHE STRING "C flags of the Debug configuration")
set(CMAKE_C_FLAGS_RELEASE "-Os -g0" CACHE STRING "C flags of the Release configuration")
set(CMAKE_ASM_FLAGS_DEBUG   "-g3" CACHE STRING "Assembler flags of the Debug configuration")
set(CMAKE_ASM_FLAGS_RELEASE "-g0" CACHE STRING "Assembler flags of the Release configuration")

# Search headers and libraries in the toolchain only, programs on the host
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE ONLY)
