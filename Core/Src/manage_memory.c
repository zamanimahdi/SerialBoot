/**
  ******************************************************************************
  * @file    manage_memory.c
  * @brief   Non-volatile boot settings of the bootloader.
  ******************************************************************************
  */

#include "manage_memory.h"

#include <stddef.h>
#include <string.h>

#include "crc32.h"
#include "bl_port.h"
#include "defines.h"

/** Number of bytes of the record that are covered by record_crc32. */
#define BOOT_SETTINGS_CRC_SIZE    offsetof(boot_settings_t, record_crc32)

/* Private functions ---------------------------------------------------------*/

/**
  * @brief  Computes the CRC-32 that protects a settings record.
  * @param  settings  Record to check.
  * @retval CRC-32 of all the fields that precede record_crc32.
  */
static uint32_t memory_settings_crc(const boot_settings_t *settings)
{
  return crc32_calculate((const uint8_t *)settings, BOOT_SETTINGS_CRC_SIZE);
}

/* Exported functions --------------------------------------------------------*/

boot_settings_status_t memory_load_settings(boot_settings_t *settings)
{
  /* A copy in RAM is used, so the record is handled the same way whether it
     comes from the Flash or from the caller */
  memcpy(settings, (const void *)BL_SETTINGS_ADDRESS, sizeof(*settings));

  size_t i = 0;
  while (i < sizeof(*settings) && ((const uint8_t *)settings)[i] == 0xff) ++i;
  if (i == sizeof(*settings))
  {
    return BOOT_SETTINGS_BLANK;
  }

  if ((settings->magic != BOOT_SETTINGS_MAGIC) || (settings->record_crc32 != memory_settings_crc(settings)))
  {
    return BOOT_SETTINGS_CORRUPT;
  }

  return BOOT_SETTINGS_VALID;
}

bool memory_save_settings(boot_settings_t *settings)
{
  settings->magic        = BOOT_SETTINGS_MAGIC;
  settings->reserved[0]  = 0xFFFFFFFFUL;
  settings->reserved[1]  = 0xFFFFFFFFUL;
  settings->record_crc32 = memory_settings_crc(settings);

  /* If the power fails between the erase and the end of the write the page
     is left blank or holds a record with a wrong CRC; both are detected by
     memory_load_settings() */
  return bl_erase(BL_SETTINGS_ADDRESS) &&
         bl_write(BL_SETTINGS_ADDRESS, (const uint8_t *)settings, sizeof(*settings));
}
