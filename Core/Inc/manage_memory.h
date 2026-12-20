/**
  ******************************************************************************
  * @file    manage_memory.h
  * @brief   Non-volatile boot settings of the bootloader.
  *
  *          The bootloader keeps one small record in its own Flash page
  *          (BL_SETTINGS_ADDRESS, the page between the bootloader and the
  *          application). The record describes the installed application:
  *          whether it is complete, how long it is and which CRC-32 it must
  *          have. The bootloader reads it after every reset to decide whether
  *          the application may be started.
  *
  *          The record is protected by its own CRC-32, so a write that was
  *          interrupted by a power failure is detected and never mistaken for
  *          a valid record.
  ******************************************************************************
  */

#ifndef MANAGE_MEMORY_H
#define MANAGE_MEMORY_H

#ifdef __cplusplus
extern "C" {
#endif

#include <stdint.h>

#include <stdbool.h>

/** Value of boot_settings_t::magic: the ASCII characters "BSET". */
#define BOOT_SETTINGS_MAGIC             0x54455342UL

/** boot_settings_t::app_state: the application is complete and verified. */
#define BOOT_APP_STATE_VALID            0x600DA990UL

/** boot_settings_t::app_state: an update was started and has not finished. */
#define BOOT_APP_STATE_UPDATING         0x0BADA990UL

/**
  * @brief Boot settings record, stored at BL_SETTINGS_ADDRESS.
  *
  *        The size of the record is a multiple of 8 bytes because the Flash
  *        is programmed in 64-bit double words.
  */
typedef struct
{
  uint32_t magic;         /*!< BOOT_SETTINGS_MAGIC, identifies the record layout      */
  uint32_t app_state;     /*!< BOOT_APP_STATE_VALID or BOOT_APP_STATE_UPDATING        */
  uint32_t app_size;      /*!< Size of the application image in bytes                 */
  uint32_t app_crc32;     /*!< CRC-32 of the application image                        */
  uint32_t app_version;   /*!< Version of the application, as given by the PC software */
  uint32_t reserved[2];   /*!< Not used, written as 0xFFFFFFFF                        */
  uint32_t record_crc32;  /*!< CRC-32 of all the fields above                         */
} boot_settings_t;

/**
  * @brief Result of memory_load_settings().
  */
typedef enum
{
  BOOT_SETTINGS_VALID = 0,  /*!< A record with a correct CRC was found                     */
  BOOT_SETTINGS_BLANK,      /*!< The settings page is erased: nothing was ever stored      */
  BOOT_SETTINGS_CORRUPT     /*!< The page holds something that is not a valid record       */
} boot_settings_status_t;

/**
  * @brief  Reads the boot settings record from the Flash and checks it.
  * @param  settings  Receives the record. Its content is only meaningful when
  *                   the function returns BOOT_SETTINGS_VALID.
  * @retval BOOT_SETTINGS_VALID, BOOT_SETTINGS_BLANK or BOOT_SETTINGS_CORRUPT.
  */
boot_settings_status_t memory_load_settings(boot_settings_t *settings);

/**
  * @brief  Stores a boot settings record: erases the settings page, programs
  *         the record and reads it back.
  *
  *         The fields magic, reserved and record_crc32 are filled in by this
  *         function; the caller only sets the app_xxx fields.
  * @param  settings  Record to store (updated with the computed fields).
  * @retval true on success, false on erase or programming error.
  */
bool memory_save_settings(boot_settings_t *settings);

#ifdef __cplusplus
}
#endif

#endif /* MANAGE_MEMORY_H */
