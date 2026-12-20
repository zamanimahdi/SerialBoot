/** @file serialboot.h Public API of the resident bootloader for Cortex-M.
 * One instance, one link. All calls except bl_receive_byte/error are foreground.
 * Define memory boundaries consistently for all objects. See bl_port.h for hooks. */
#ifndef SERIALBOOT_H
#define SERIALBOOT_H
#include "bl_port.h"
#include "crc32.h"
#include "software_update.h"
#include "usart_functions.h"

/** Call once before peripheral initialization. A validated start request jumps
 * to the application and never returns. Otherwise configure clocks and UART. */
static inline void bl_boot_early(void) { software_update_boot(); }

/** Call once after configuring clocks, the ms timebase and UART, with RX still
 * disabled. Enables buffering before checking the installed image, so a request
 * arriving during CRC validation is dispatched by the first foreground poll. */
static inline void bl_boot_init(void)
{
    crc32_init();
    usart_functions_init();
    software_update_init();
}

/** Call continuously in the main loop. Executes at most one frame, including
 * blocking flash operations and TX. May request a reset after RUN or timeout. */
static inline void bl_boot_poll(void)
{
    usart_process();
    software_update_task();
}
#endif
