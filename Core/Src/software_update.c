/**
  ******************************************************************************
  * @file    software_update.c
  * @brief   Firmware update engine and boot logic of the bootloader.
  *
  *          How a power failure is survived at any moment of an update:
  *
  *            START   settings = UPDATING  -> application area erased
  *            DATA    records programmed one after the other
  *            END     CRC-32 verified      -> settings = VALID
  *
  *          The application is only started while the settings record says
  *          VALID and the CRC-32 of the application area matches the record.
  *          Between START and END the record says UPDATING, so an image that
  *          is only partly programmed is never executed; the bootloader
  *          simply waits for the update to be repeated.
  ******************************************************************************
  */

#include "software_update.h"

#include <string.h>

#include "aes_ccm.h"
#include "bl_port.h"
#include "bl_epoch.h"
#include "crc32.h"
#include "defines.h"
#include "little_endian.h"
#include "manage_memory.h"


#if BL_AES_ENABLE
#include "aes_key.h"

#if defined(BL_AES_KEY_IS_EXAMPLE) && !BL_TEST_LEGACY
#error "Provision private keys before building the bootloader"
#elif defined(BL_AES_KEY_IS_EXAMPLE)
#warning "The bootloader is built with the public example AES key of aes_key.h - generate your own key before production"
#endif
#endif /* BL_AES_ENABLE */

/* Private types -------------------------------------------------------------*/

/**
  * @brief State of the update session.
  */
typedef struct
{
  bool     active;          /*!< A session is open: START accepted, END not yet received */
  bool     finished;        /*!< The last session ended successfully                     */
  uint32_t image_size;      /*!< Size of the image announced by the header               */
  uint32_t image_crc32;     /*!< CRC-32 of the image announced by the header             */
  uint32_t image_version;   /*!< Version of the image announced by the header            */
  uint32_t bytes_written;   /*!< Number of image bytes programmed so far                 */
  uint16_t next_index;      /*!< Index of the record expected next (first record = 1)    */
#if BL_AES_ENABLE
  uint8_t  image_nonce[BL_IMAGE_NONCE_SIZE];  /*!< Random nonce of the image             */
#endif
} update_session_t;

/* Private variables ---------------------------------------------------------*/

/** The update session. */
static update_session_t s_update;

/** Result of the last check of the installed application. */
static bool s_app_valid;

/** The application asked for the bootloader before the last reset. */
static bool s_stay_requested;

/** Time of the last valid frame of the PC software. */
static uint32_t s_activity_tick;

/** Silence after which a valid application is started. */
static uint32_t s_idle_timeout;

/** Time of the last pass through software_update_task(). */
static uint32_t s_task_tick;

/** State of the status LED and time of its last change. */
static bool     s_led_on;
static uint32_t s_led_tick;

#if BL_AES_ENABLE
/** The secret key (stored in the Flash) and its expanded form. */
static const uint8_t s_aes_key[] = BL_AES_KEY;
static aes_ctx_t     s_aes;

/** Compile time check: the key must be 16, 24 or 32 bytes long. */
typedef char aes_key_size_check[((sizeof(s_aes_key) == 16U) || (sizeof(s_aes_key) == 24U) ||
                                 (sizeof(s_aes_key) == 32U)) ? 1 : -1];
#endif /* BL_AES_ENABLE */

/* Private functions ---------------------------------------------------------*/

/**
  * @brief  Checks that the first two entries of the application vector table
  *         can belong to a real program: the initial stack pointer must point
  *         into the RAM and the reset handler into the application area.
  *
  *         This rejects an erased Flash as well as an image that was linked
  *         for the wrong address (for example for 0x08000000).
  * @retval true if the vector table looks sane.
  */
static bool app_vector_table_is_plausible(uint32_t size)
{
  const uint32_t *vectors       = (const uint32_t *)BL_APP_ADDRESS;
  uint32_t        stack_pointer = vectors[0];
  uint32_t        reset_handler = vectors[1];

  if ((stack_pointer <= BL_RAM_START) || (stack_pointer > BL_RAM_END) || ((stack_pointer & 3U) != 0U))
  {
    return false;
  }

  /* Bit 0 of a Cortex-M code address is always set (Thumb state) */
  if (((reset_handler & 1U) == 0U) || (reset_handler < BL_APP_ADDRESS) || (reset_handler >= BL_APP_ADDRESS + size))
  {
    return false;
  }

  return true;
}

/**
  * @brief  Decides whether the installed application may be started.
  *
  *         - Settings record valid: the record must say VALID and the CRC-32
  *           of the application area must match the record.
  *         - Settings page blank (application programmed with a debugger):
  *           allowed if BL_ALLOW_UNVERIFIED_APP is set.
  *         - Anything else: not startable.
  *         In all cases the vector table must look sane.
  * @retval true if the application may be started.
  */
static bool app_check(void)
{
  boot_settings_t settings;

  if (!app_vector_table_is_plausible(BL_APP_MAX_SIZE))
  {
    return false;
  }

  switch (memory_load_settings(&settings))
  {
    case BOOT_SETTINGS_VALID:
      if ((settings.app_state != BOOT_APP_STATE_VALID) ||
          (settings.app_size < 8U) || (settings.app_size > BL_APP_MAX_SIZE) ||
          !app_vector_table_is_plausible(settings.app_size))
      {
        return false;
      }
      return crc32_calculate((const uint8_t *)BL_APP_ADDRESS, settings.app_size) == settings.app_crc32;

    case BOOT_SETTINGS_BLANK:
      return (BL_ALLOW_UNVERIFIED_APP != 0);

    default:
      return false;
  }
}

#if BL_AES_ENABLE
/**
  * @brief  Builds the AES-CCM nonce of a record: the nonce of the image
  *         followed by the record index in big endian order.
  * @param  nonce  Receives the AES_CCM_NONCE_SIZE bytes of the nonce.
  * @param  index  Record index (0 = image header, 1.. = data records).
  * @retval None
  */
static void update_build_nonce(uint8_t nonce[AES_CCM_NONCE_SIZE], uint16_t index)
{
  memcpy(nonce, s_update.image_nonce, BL_IMAGE_NONCE_SIZE);
  nonce[BL_IMAGE_NONCE_SIZE]      = (uint8_t)(index >> 8);
  nonce[BL_IMAGE_NONCE_SIZE + 1U] = (uint8_t)index;
}
#endif /* BL_AES_ENABLE */

/**
  * @brief  Stores the boot settings record for the image of the session.
  * @param  app_state  BOOT_APP_STATE_UPDATING or BOOT_APP_STATE_VALID.
  * @retval true if the settings were committed and verified.
  */
static bool update_save_settings(uint32_t app_state)
{
  boot_settings_t settings;

  settings.app_state   = app_state;
  settings.app_size    = s_update.image_size;
  settings.app_crc32   = s_update.image_crc32;
  settings.app_version = s_update.image_version;

  return memory_save_settings(&settings);
}

/**
  * @brief  Drives the status LED: one short flash per second while waiting,
  *         fast blinking while an update is running.
  * @param  now  Current time in milliseconds.
  * @retval None
  */
static void led_task(uint32_t now)
{
  uint32_t on_time  = s_update.active ? BL_LED_UPDATE_ON_MS  : BL_LED_IDLE_ON_MS;
  uint32_t off_time = s_update.active ? BL_LED_UPDATE_OFF_MS : BL_LED_IDLE_OFF_MS;
  uint32_t elapsed  = now - s_led_tick;

  if (s_led_on)
  {
    if (elapsed >= on_time)
    {
      bl_indicator(false);
      s_led_on   = false;
      s_led_tick = now;
    }
  }
  else if (elapsed >= off_time)
  {
    bl_indicator(true);
    s_led_on   = true;
    s_led_tick = now;
  }
  else
  {
    /* Nothing to change yet */
  }
}

/* Boot logic ----------------------------------------------------------------*/

void software_update_boot(void)
{
  uint32_t request = bl_request();
#if !BL_TEST_LEGACY
  /* No UART commands or app wake authorization without a durable epoch. */
  bl_epoch = bl_epoch_reserve();
#endif

  if (request == 1U)
  {
    /* The application wants an update: stay in the bootloader */
    s_stay_requested = true;
    return;
  }

  if ((request == 2U) || (BL_BOOT_WAIT_MS == 0UL))
  {
    bool valid;

    /* The CRC unit is the only peripheral used here; it is put back into
       its reset state so the application finds the hardware untouched */
    crc32_init();
    valid = app_check();
    crc32_deinit();

    if (valid)
    {
      jump_to_app();
    }
  }

  /* Otherwise: continue as a bootloader and listen for the PC software */
}



void software_update_init(void)
{
  uint32_t now = bl_millis();

#if BL_AES_ENABLE
  /* The key length was checked at compile time, so this cannot fail */
  (void)aes_init(&s_aes, s_aes_key, (uint16_t)(sizeof(s_aes_key) * 8U));
#endif

  memset(&s_update, 0, sizeof(s_update));
  s_app_valid = app_check();

  /* After a normal reset the PC software only gets the short listening
     window; when the application asked for an update it gets the long one */
  s_activity_tick = now;
  s_idle_timeout  = (s_stay_requested || (BL_BOOT_WAIT_MS == 0UL)) ? BL_STAY_TIMEOUT_MS : BL_BOOT_WAIT_MS;

  s_task_tick = now;
  s_led_tick  = now;
  s_led_on    = true;
  bl_indicator(true);
}

void software_update_task(void)
{
  uint32_t now = bl_millis();

  /* Once per millisecond is enough */
  if (now == s_task_tick)
  {
    return;
  }
  s_task_tick = now;

  bl_watchdog();
  led_task(now);

  /* Nobody is talking to the bootloader: give the application its turn */
  if (s_app_valid && !s_update.active && ((now - s_activity_tick) >= s_idle_timeout))
  {
    software_update_run_application();
  }
}

void software_update_activity(void)
{
  s_activity_tick = bl_millis();
  s_idle_timeout  = BL_STAY_TIMEOUT_MS;
}

bool software_update_app_is_valid(void)
{
  return s_app_valid;
}

void software_update_run_application(void)
{
  /* The jump itself is done by software_update_boot() after the reset, when
     the clock and all the peripherals are back in their reset state */
  bl_restart_app();
}

/* Commands of the PC software -----------------------------------------------*/

uint16_t software_update_get_info(uint8_t *buffer)
{
  boot_settings_t settings;
  uint8_t         flags = 0U;
  uint16_t        key_bits = 0U;

  memset(&settings, 0, sizeof(settings));
  if ((memory_load_settings(&settings) != BOOT_SETTINGS_VALID) || (settings.app_state != BOOT_APP_STATE_VALID))
  {
    /* Nothing reliable is known about the installed application */
    settings.app_size    = 0U;
    settings.app_crc32   = 0U;
    settings.app_version = 0U;
  }

#if BL_AES_ENABLE
  flags   |= BL_INFO_FLAG_ENCRYPTED;
  key_bits = (uint16_t)(sizeof(s_aes_key) * 8U);
#endif
  if (s_app_valid)
  {
    flags |= BL_INFO_FLAG_APP_VALID;
  }
  if (s_update.active)
  {
    flags |= BL_INFO_FLAG_UPDATE_ACTIVE;
  }

  buffer[0] = BL_PROTOCOL_VERSION;
  buffer[1] = BL_VERSION_MAJOR;
  buffer[2] = BL_VERSION_MINOR;
  buffer[3] = flags;
  put_le16(&buffer[4], key_bits);
  put_le16(&buffer[6], BL_DATA_CHUNK_MAX);
  put_le32(&buffer[8], BL_APP_ADDRESS);
  put_le32(&buffer[12], BL_APP_MAX_SIZE);
  put_le32(&buffer[16], settings.app_size);
  put_le32(&buffer[20], settings.app_crc32);
  put_le32(&buffer[24], settings.app_version);
  bl_uid(&buffer[28]);

  return BL_INFO_SIZE;
}

bl_status_t software_update_start(uint8_t *payload, uint16_t length)
{
  const uint8_t *header;
  uint32_t       image_size;
  uint32_t       address;

#if BL_AES_ENABLE
  uint8_t  nonce[AES_CCM_NONCE_SIZE];
  uint8_t *sealed_header = &payload[BL_IMAGE_NONCE_SIZE];

  if (length != (BL_IMAGE_NONCE_SIZE + BL_IMAGE_HEADER_SIZE + BL_IMAGE_TAG_SIZE))
  {
    return BL_STATUS_BAD_LENGTH;
  }

  /* The header is record 0 of the image. Use a local copy of the image nonce:
     a running session must not be disturbed by a START that is not authentic */
  memcpy(nonce, payload, BL_IMAGE_NONCE_SIZE);
  nonce[BL_IMAGE_NONCE_SIZE]      = 0U;
  nonce[BL_IMAGE_NONCE_SIZE + 1U] = 0U;

  if (!aes_ccm_decrypt(&s_aes, nonce, NULL, 0U, sealed_header, BL_IMAGE_HEADER_SIZE,
                       &sealed_header[BL_IMAGE_HEADER_SIZE], BL_IMAGE_TAG_SIZE))
  {
    return BL_STATUS_AUTH_FAILED;
  }
  header = sealed_header;
#else
  if (length != BL_IMAGE_HEADER_SIZE)
  {
    return BL_STATUS_BAD_LENGTH;
  }
  header = payload;
#endif /* BL_AES_ENABLE */

  image_size = get_le32(&header[4]);
  if ((get_le32(&header[0]) != BL_IMAGE_MAGIC) || (image_size < 8U) || (image_size > BL_APP_MAX_SIZE))
  {
    return BL_STATUS_BAD_IMAGE;
  }

  /* The header is accepted: a new session replaces whatever was going on */
  memset(&s_update, 0, sizeof(s_update));
  s_update.image_size    = image_size;
  s_update.image_crc32   = get_le32(&header[8]);
  s_update.image_version = get_le32(&header[12]);
  s_update.next_index    = 1U;
#if BL_AES_ENABLE
  memcpy(s_update.image_nonce, payload, BL_IMAGE_NONCE_SIZE);
#endif

  /* Point of no return: record that the application is being replaced
     before the first page of it is erased */
  s_app_valid = false;
  if (!update_save_settings(BOOT_APP_STATE_UPDATING))
  {
    return BL_STATUS_FLASH_ERROR;
  }

  /* Erase the whole application area, so nothing of an older and longer
     application is left behind the new image */
  for (address = BL_APP_ADDRESS; address < BL_APP_END_ADDRESS; address += BL_FLASH_PAGE_SIZE)
  {
    bl_watchdog();
    if (!bl_erase(address))
    {
      return BL_STATUS_FLASH_ERROR;
    }
  }

  s_update.active = true;
  return BL_STATUS_OK;
}

bl_status_t software_update_data(uint8_t *payload, uint16_t length, uint16_t *next_index)
{
  uint8_t *data = &payload[BL_RECORD_INDEX_SIZE];
  uint16_t index;
  uint32_t data_size;
  uint32_t remaining;
#if BL_AES_ENABLE
  const uint16_t overhead = BL_RECORD_INDEX_SIZE + BL_IMAGE_TAG_SIZE;
  uint8_t        nonce[AES_CCM_NONCE_SIZE];
#else
  const uint16_t overhead = BL_RECORD_INDEX_SIZE;
#endif

  *next_index = s_update.next_index;

  if (!s_update.active)
  {
    return BL_STATUS_BAD_STATE;
  }
  if (length <= overhead)
  {
    return BL_STATUS_BAD_LENGTH;
  }

  index     = get_le16(payload);
  data_size = (uint32_t)length - overhead;
  remaining = s_update.image_size - s_update.bytes_written;

  /* The record that was just programmed, sent again because its response got
     lost: it is already in the Flash, so only the acknowledge is repeated */
  if ((index != 0U) && ((uint16_t)(index + 1U) == s_update.next_index))
  {
    return BL_STATUS_OK;
  }
  if (index != s_update.next_index)
  {
    return BL_STATUS_BAD_SEQUENCE;
  }

  /* The record must fit in the image, and only the last record may have a
     size that is not a whole number of Flash double words */
  if ((data_size > BL_DATA_CHUNK_MAX) || (data_size > remaining) ||
      (((data_size % 8U) != 0U) && (data_size != remaining)))
  {
    return BL_STATUS_BAD_LENGTH;
  }

#if BL_AES_ENABLE
  /* Nothing reaches the Flash before its authentication tag is verified */
  update_build_nonce(nonce, index);
  if (!aes_ccm_decrypt(&s_aes, nonce, NULL, 0U, data, (uint16_t)data_size, &data[data_size], BL_IMAGE_TAG_SIZE))
  {
    return BL_STATUS_AUTH_FAILED;
  }
#endif

  bl_watchdog();
  if (!bl_write(BL_APP_ADDRESS + s_update.bytes_written, data, data_size))
  {
    /* The content of the Flash is undefined now: the update must be restarted */
    s_update.active = false;
    return BL_STATUS_FLASH_ERROR;
  }

  s_update.bytes_written += data_size;
  s_update.next_index++;
  *next_index = s_update.next_index;

  return BL_STATUS_OK;
}

bl_status_t software_update_finish(uint32_t *crc32)
{
  *crc32 = 0U;

  if (!s_update.active)
  {
    /* END repeated because its response got lost: confirm the result again */
    if (s_update.finished)
    {
      *crc32 = s_update.image_crc32;
      return BL_STATUS_OK;
    }
    return BL_STATUS_BAD_STATE;
  }
  if (s_update.bytes_written != s_update.image_size)
  {
    /* Records are still missing; the session stays open for them */
    return BL_STATUS_BAD_STATE;
  }

  s_update.active = false;

  bl_watchdog();
  *crc32 = crc32_calculate((const uint8_t *)BL_APP_ADDRESS, s_update.image_size);
  if (*crc32 != s_update.image_crc32)
  {
    return BL_STATUS_CRC_MISMATCH;
  }
  if (!app_vector_table_is_plausible(s_update.image_size))
  {
    return BL_STATUS_BAD_IMAGE;
  }

  if (!update_save_settings(BOOT_APP_STATE_VALID))
  {
    return BL_STATUS_FLASH_ERROR;
  }

  s_update.finished = true;
  s_app_valid       = true;

  return BL_STATUS_OK;
}
