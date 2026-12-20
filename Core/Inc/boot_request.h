/**
  ******************************************************************************
  * @file    boot_request.h
  * @brief   Boot request mailbox shared by the bootloader and the application.
  *
  *          The mailbox is one 32-bit word at a fixed RAM address. RAM keeps
  *          its content over a software reset, so the word is used to pass a
  *          request from the code that runs before the reset to the bootloader
  *          that runs after it:
  *
  *            - the application writes BOOT_REQUEST_ENTER_BOOTLOADER and
  *              resets: the bootloader stays in update mode instead of
  *              starting the application (see bootloader_enter());
  *            - the bootloader writes BOOT_REQUEST_START_APPLICATION and
  *              resets: it then starts the application first thing after the
  *              reset, while every peripheral is still in its reset state.
  *
  *          The bootloader keeps the mailbox out of its own RAM (the linker
  *          script ends RAM 8 bytes early). Reserve the same 8 bytes in the
  *          application. The word at BOOT_REQUEST_ADDRESS - 4 holds the boot
  *          number passed to the optional authenticated wake listener.
  *
  *          This header has no dependency on the rest of the bootloader. Copy
  *          it into the application project to request an update from there.
  ******************************************************************************
  */

#ifndef BOOT_REQUEST_H
#define BOOT_REQUEST_H

#ifdef __cplusplus
extern "C" {
#endif

#include <stdint.h>

#include "main.h"   /* CMSIS device header: __disable_irq(), NVIC_SystemReset() */

/** Address of the mailbox: the last word of the 8 KB RAM of the STM32G030. */
#ifndef BOOT_REQUEST_ADDRESS
#define BOOT_REQUEST_ADDRESS            0x20001FFCUL
#endif

/** No request: the mailbox is cleared as soon as the bootloader has read it. */
#define BOOT_REQUEST_NONE               0x00000000UL

/** Written by the application: stay in the bootloader and wait for an update. */
#define BOOT_REQUEST_ENTER_BOOTLOADER   0xB007104DUL

/** Written by the bootloader: start the application right after the reset. */
#define BOOT_REQUEST_START_APPLICATION  0x57A27A99UL

/**
  * @brief  Writes a request into the mailbox.
  * @param  request  One of the BOOT_REQUEST_xxx values.
  * @retval None
  */
static inline void boot_request_write(uint32_t request)
{
  *(volatile uint32_t *)BOOT_REQUEST_ADDRESS = request;
}

/**
  * @brief  Reads the mailbox and clears it, so a request is served only once.
  * @retval The request that was pending (BOOT_REQUEST_NONE if there was none;
  *         any other unknown value is the random content of the RAM after a
  *         power-up and must be treated like BOOT_REQUEST_NONE).
  */
static inline uint32_t boot_request_take(void)
{
  uint32_t request = *(volatile uint32_t *)BOOT_REQUEST_ADDRESS;

  *(volatile uint32_t *)BOOT_REQUEST_ADDRESS = BOOT_REQUEST_NONE;
  return request;
}

/**
  * @brief  Restarts the microcontroller into the bootloader (update mode).
  *
  *         Call this from the application, for example when the "firmware
  *         update" command is received. The bootloader then waits for the PC
  *         software; if no update arrives within BL_STAY_TIMEOUT_MS it starts
  *         the application again.
  * @retval None (this function does not return)
  */
static inline void bootloader_enter(void)
{
  __disable_irq();
  boot_request_write(BOOT_REQUEST_ENTER_BOOTLOADER);
  NVIC_SystemReset();
}

#ifdef __cplusplus
}
#endif

#endif /* BOOT_REQUEST_H */
