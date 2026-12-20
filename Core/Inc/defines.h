/**
  ******************************************************************************
  * @file    defines.h
  * @brief   Project-wide configuration of the RS-485 bootloader.
  *
  *          See bl_config.h for the G030 UART, bl_port.h for board hooks,
  *          and the linker script for placement. Keep memory limits in sync.
  *          Production requires private keys and validated installations.
  ******************************************************************************
  */

#ifndef DEFINES_H
#define DEFINES_H

#ifdef __cplusplus
extern "C" {
#endif

#include <stdbool.h>
#include <stdint.h>

#ifndef BL_EXTERNAL_PORT
#include "main.h"
#endif

/* ---------------------------------------------------------------------------*/
/* Bootloader version (reported to the PC software by the GET_INFO command)   */
/* ---------------------------------------------------------------------------*/
#define BL_VERSION_MAJOR                3U
#define BL_VERSION_MINOR                0U

/* ---------------------------------------------------------------------------*/
/* Memory map                                                                 */
/*                                                                            */
/*   STM32G030F6: 32 KB of Flash in 2 KB pages, 8 KB of RAM.                  */
/*                                                                            */
/*   0x08000000 - 0x080027FF   bootloader            (pages 0..4,  10 KB)     */
/*   0x08002800 - 0x080037FF   replay journal        (pages 5..6,   4 KB)     */
/*   0x08003800 - 0x08003FFF   boot settings record  (page  7,      2 KB)     */
/*   0x08004000 - 0x08007FFF   application           (pages 8..15, 16 KB)     */
/*                                                                            */
/*   0x20000000 - 0x20001FF7   RAM of the bootloader                          */
/*   0x20001FF8 - 0x20001FFF   boot request mailbox (see boot_request.h)      */
/*                                                                            */
/*   The linker script (STM32G030F6PX_FLASH.ld) must describe the same        */
/*   layout: FLASH length 10 KB and RAM length 8 KB - 8 bytes.                */
/* ---------------------------------------------------------------------------*/

/** Size of one Flash page (the erase granularity) in bytes. */
#ifndef BL_FLASH_PAGE_SIZE
#define BL_FLASH_PAGE_SIZE              0x800UL
#endif

/** Address of the Flash page that holds the boot settings record. */
#ifndef BL_SETTINGS_ADDRESS
#define BL_SETTINGS_ADDRESS             0x08003800UL
#endif

/** Two erase pages outside the bootloader, application and settings. */
#ifndef BL_EPOCH_ADDRESS
#define BL_EPOCH_ADDRESS (BL_SETTINGS_ADDRESS - 2UL * BL_FLASH_PAGE_SIZE)
#endif
#if (BL_EPOCH_ADDRESS % BL_FLASH_PAGE_SIZE) || BL_EPOCH_ADDRESS >= BL_SETTINGS_ADDRESS || (BL_SETTINGS_ADDRESS - BL_EPOCH_ADDRESS < 2UL * BL_FLASH_PAGE_SIZE)
#error "Reserve two separate aligned flash pages for the boot journal"
#endif

/** First address of the application (its vector table). */
#ifndef BL_APP_ADDRESS
#define BL_APP_ADDRESS                  0x08004000UL
#endif

/** First address after the application area (= end of the Flash memory). */
#ifndef BL_APP_END_ADDRESS
#define BL_APP_END_ADDRESS              0x08008000UL
#endif

/** Largest application image that fits in the application area, in bytes. */
#define BL_APP_MAX_SIZE                 (BL_APP_END_ADDRESS - BL_APP_ADDRESS)

/** First address of the RAM. */
#ifndef BL_RAM_START
#define BL_RAM_START                    0x20000000UL
#endif

/** First address after the RAM. */
#ifndef BL_RAM_END
#define BL_RAM_END                      0x20002000UL
#endif

/* ---------------------------------------------------------------------------*/
/* Optional features                                                          */
/* ---------------------------------------------------------------------------*/

/**
  * AES encryption of the firmware transfer.
  *   1: the firmware must be sent AES-CCM encrypted and authenticated with the
  *      key of aes_key.h. Nothing is erased or written unless the data proves
  *      that the sender knows the key.
  *   0: the firmware is sent as plain data (protected by CRC-32 only).
  */
#ifndef BL_AES_ENABLE
#define BL_AES_ENABLE                   1
#endif

/**
  * What to do when the settings page is blank, i.e. the application was
  * programmed with a debugger and never through the bootloader.
  *   1: start it if its vector table looks sane (no CRC is known to check it).
  *   0: only start applications that were installed through the bootloader.
  */
#ifndef BL_ALLOW_UNVERIFIED_APP
#define BL_ALLOW_UNVERIFIED_APP         0
#endif

/* ---------------------------------------------------------------------------*/
/* Timing (all values in milliseconds)                                        */
/* ---------------------------------------------------------------------------*/

/**
  * Time the bootloader listens for the PC software after a power-up or pin
  * reset before it starts a valid application. This window makes it possible
  * to update a device whose application cannot request the bootloader itself.
  * Set to 0 to start a valid application immediately.
  */
#ifndef BL_BOOT_WAIT_MS
#define BL_BOOT_WAIT_MS                 500UL
#endif

/**
  * Once the bootloader was entered on request (by the application or by a
  * frame of the PC software) it returns to a valid application after this
  * time without any valid frame.
  */
#ifndef BL_STAY_TIMEOUT_MS
#define BL_STAY_TIMEOUT_MS              (5UL * 60UL * 1000UL)
#endif

/**
  * A partially received frame is discarded when the line stays silent for this
  * long. It must be shorter than the shortest reply timeout of the PC software.
  */
#ifndef BL_FRAME_TIMEOUT_MS
#define BL_FRAME_TIMEOUT_MS             200UL
#endif

/** Delay between enabling the RS-485 driver and the first transmitted byte. */
#ifndef BL_RS485_TX_ENABLE_DELAY_MS
#define BL_RS485_TX_ENABLE_DELAY_MS     1UL
#endif

/** Delay between the last transmitted byte and releasing the RS-485 driver. */
#ifndef BL_RS485_TX_DISABLE_DELAY_MS
#define BL_RS485_TX_DISABLE_DELAY_MS    1UL
#endif

/** LED pattern while waiting for the PC software: one short flash per second. */
#define BL_LED_IDLE_ON_MS               100UL
#define BL_LED_IDLE_OFF_MS              900UL

/** LED pattern while an update is running: fast blinking. */
#define BL_LED_UPDATE_ON_MS             100UL
#define BL_LED_UPDATE_OFF_MS            100UL

/* ---------------------------------------------------------------------------*/
/* Communication buffer                                                       */
/* ---------------------------------------------------------------------------*/

/**
  * Largest number of firmware bytes carried by one DATA frame. It sizes the
  * receive buffer and is reported to the PC software, which never sends more.
  * Must be a multiple of 8 (the Flash is programmed in 64-bit double words).
  */
#ifndef BL_DATA_CHUNK_MAX
#define BL_DATA_CHUNK_MAX               1024U
#endif

/* ---------------------------------------------------------------------------*/
/* Board support                                                              */
/* ---------------------------------------------------------------------------*/

/**
  * Millisecond tick counter, incremented by SysTick_Handler(). The variable has
  * the same name and type as the tick of the STM32 HAL, so the libraries also
  * build unchanged in a HAL based project.
  */
#include "bl_config.h"
#ifndef BL_EXTERNAL_PORT
extern volatile uint32_t uwTick;

/** Current time in milliseconds. */
#define BL_GET_TICK()                   (uwTick)

/** Blocking delay in milliseconds. */
#define BL_DELAY_MS(ms)                 LL_mDelay(ms)

#if BL_RS485

/** RS-485 transceiver direction: drive the bus / listen to the bus. */
#define BL_RS485_TX_MODE()              LL_GPIO_SetOutputPin(RS485_DIR_GPIO_Port, RS485_DIR_Pin)
#define BL_RS485_RX_MODE()              LL_GPIO_ResetOutputPin(RS485_DIR_GPIO_Port, RS485_DIR_Pin)

#else
#define BL_RS485_TX_MODE() ((void)0)
#define BL_RS485_RX_MODE() ((void)0)
#endif

/** Status LED. */
#define BL_LED_ON()                     LL_GPIO_SetOutputPin(LED_GPIO_Port, LED_Pin)
#define BL_LED_OFF()                    LL_GPIO_ResetOutputPin(LED_GPIO_Port, LED_Pin)

/**
  * Reloads the independent watchdog. The bootloader never starts the watchdog,
  * but it may be running when the "hardware watchdog" option bit is set. The
  * write is ignored when the watchdog is stopped.
  */
#define BL_WATCHDOG_RELOAD()            do { IWDG->KR = 0x0000AAAAUL; } while (0)

/* ---------------------------------------------------------------------------*/
#endif /* STM32G0 board */
#if BL_SETTINGS_ADDRESS + BL_FLASH_PAGE_SIZE > BL_APP_ADDRESS || BL_APP_END_ADDRESS <= BL_APP_ADDRESS || BL_APP_END_ADDRESS % BL_FLASH_PAGE_SIZE
#error "Invalid or overlapping flash regions"
#endif
/* Consistency checks                                                         */
/* ---------------------------------------------------------------------------*/
#if (BL_DATA_CHUNK_MAX % 8U) != 0U || BL_DATA_CHUNK_MAX < 32U || BL_DATA_CHUNK_MAX > 4096U
#error "BL_DATA_CHUNK_MAX must be 32..4096 and a multiple of 8"
#endif

#if (BL_APP_ADDRESS % BL_FLASH_PAGE_SIZE) != 0U || (BL_SETTINGS_ADDRESS % BL_FLASH_PAGE_SIZE) != 0U
#error "BL_APP_ADDRESS and BL_SETTINGS_ADDRESS must be aligned on a Flash page"
#endif

#ifdef __cplusplus
}
#endif

#endif /* DEFINES_H */
