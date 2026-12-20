/**
  ******************************************************************************
  * @file    software_update.h
  * @brief   Firmware update engine and boot logic of the bootloader.
  *
  *          This module owns everything that concerns the application image:
  *
  *          Boot logic
  *            - software_update_boot() runs first thing after a reset and
  *              starts the application when nothing else is requested;
  *            - software_update_task() returns to the application when the
  *              PC software stays silent.
  *
  *          Update session (driven by the commands of usart_functions.c)
  *            - software_update_start()  : checks the image header, marks the
  *                                         application as "being updated" and
  *                                         erases the application area;
  *            - software_update_data()   : decrypts, authenticates and
  *                                         programs one record of the image;
  *            - software_update_finish() : verifies the CRC-32 of the whole
  *                                         image and marks it valid.
  *
  *          With BL_AES_ENABLE the image header and every record are sealed
  *          with AES-CCM. The 13-byte CCM nonce of a record is the 11-byte
  *          random nonce of the image followed by the 16-bit record index
  *          (big endian); index 0 is the header, the data records count from
  *          1. Nothing is erased or programmed before its authentication tag
  *          has been verified, so only the owner of the key can change the
  *          Flash, and records cannot be reordered or moved to another image.
  ******************************************************************************
  */

#ifndef SOFTWARE_UPDATE_H
#define SOFTWARE_UPDATE_H

#ifdef __cplusplus
extern "C" {
#endif

#include <stdbool.h>
#include <stdint.h>

/* Protocol constants --------------------------------------------------------*/

/** Version of the update protocol, reported by GET_INFO. */
#define BL_PROTOCOL_VERSION             1U

/** Magic number of the image header: the ASCII characters "BLFW". */
#define BL_IMAGE_MAGIC                  0x57464C42UL

/**
  * Size of the image header in bytes. All fields are little endian:
  *   offset  0  uint32  BL_IMAGE_MAGIC
  *   offset  4  uint32  size of the image in bytes
  *   offset  8  uint32  CRC-32 of the image
  *   offset 12  uint32  version of the image (free format, for information)
  */
#define BL_IMAGE_HEADER_SIZE            16U

/** Size of the random nonce that identifies one encrypted image. */
#define BL_IMAGE_NONCE_SIZE             11U

/** Size of the AES-CCM authentication tag of the header and of each record. */
#define BL_IMAGE_TAG_SIZE               8U

/** Size of the record index that starts the payload of a DATA command. */
#define BL_RECORD_INDEX_SIZE            2U

/**
  * Size of the device information block returned by software_update_get_info().
  * All fields are little endian:
  *   offset  0  uint8      BL_PROTOCOL_VERSION
  *   offset  1  uint8      BL_VERSION_MAJOR
  *   offset  2  uint8      BL_VERSION_MINOR
  *   offset  3  uint8      BL_INFO_FLAG_xxx
  *   offset  4  uint16     length of the AES key in bits (0 without encryption)
  *   offset  6  uint16     BL_DATA_CHUNK_MAX
  *   offset  8  uint32     BL_APP_ADDRESS
  *   offset 12  uint32     BL_APP_MAX_SIZE
  *   offset 16  uint32     size of the installed application (0 if none)
  *   offset 20  uint32     CRC-32 of the installed application
  *   offset 24  uint32     version of the installed application
  *   offset 28  uint8[12]  96-bit unique identifier of the microcontroller
  */
#define BL_INFO_SIZE                    40U

/** The firmware must be sent AES-CCM encrypted (BL_AES_ENABLE = 1). */
#define BL_INFO_FLAG_ENCRYPTED          0x01U

/** A valid application is installed and can be started. */
#define BL_INFO_FLAG_APP_VALID          0x02U

/** An update session is in progress (between START and END). */
#define BL_INFO_FLAG_UPDATE_ACTIVE      0x04U

/**
  * @brief Result of a command, sent to the PC software as the first byte of
  *        every response.
  */
typedef enum
{
  BL_STATUS_OK             = 0x00,  /*!< The command was executed                                   */
  BL_STATUS_BAD_COMMAND    = 0x01,  /*!< Unknown command code                                       */
  BL_STATUS_BAD_LENGTH     = 0x02,  /*!< The payload has the wrong size for this command            */
  BL_STATUS_BAD_STATE      = 0x03,  /*!< The command is not allowed now (e.g. DATA before START)    */
  BL_STATUS_AUTH_FAILED    = 0x04,  /*!< AES-CCM tag mismatch: wrong key or damaged data            */
  BL_STATUS_BAD_IMAGE      = 0x05,  /*!< Not a usable image: bad header, size or vector table       */
  BL_STATUS_BAD_SEQUENCE   = 0x06,  /*!< Unexpected record index                                    */
  BL_STATUS_FLASH_ERROR    = 0x07,  /*!< Erasing or programming the Flash failed                    */
  BL_STATUS_CRC_MISMATCH   = 0x08,  /*!< The CRC-32 of the programmed image is wrong                */
  BL_STATUS_NO_APPLICATION = 0x09   /*!< There is no valid application to start                     */
} bl_status_t;

/* Boot logic ----------------------------------------------------------------*/

/**
  * @brief  Early boot decision. Call it at the very beginning of main(),
  *         before any peripheral or clock is configured.
  *
  *         The application is started immediately - and this function does
  *         not return - when it is valid and
  *           - the bootloader itself asked for it before the reset
  *             (BOOT_REQUEST_START_APPLICATION), or
  *           - no listening window is configured (BL_BOOT_WAIT_MS = 0) and
  *             the application did not request an update.
  *         In every other case the function returns and main() continues
  *         with the normal initialisation of the bootloader.
  * @retval None
  */
void software_update_boot(void);

/**
  * @brief  Initialises the update engine. Call it once after the peripherals
  *         (clock, tick, CRC) are running.
  * @retval None
  */
void software_update_init(void);

/**
  * @brief  Periodic housekeeping, called from the main loop: drives the status
  *         LED, reloads the watchdog and restarts into a valid application
  *         once the PC software has been silent for long enough.
  * @retval None
  */
void software_update_task(void);

/**
  * @brief  Tells the update engine that a valid frame was received. This
  *         keeps the bootloader active for another BL_STAY_TIMEOUT_MS.
  * @retval None
  */
void software_update_activity(void);

/**
  * @brief  Tells whether a valid, startable application is installed.
  * @retval true if the application passed all the checks.
  */
bool software_update_app_is_valid(void);

/**
  * @brief  Restarts the microcontroller and starts the application right
  *         after the reset, with all the hardware in its reset state.
  * @retval None (this function does not return)
  */
void software_update_run_application(void);

/**
  * @brief  Transfers control to the application at BL_APP_ADDRESS: selects its
  *         vector table, loads its stack pointer and jumps to its reset
  *         handler. The caller must have checked that the application is
  *         valid. Only meant to be called while the hardware is still in its
  *         reset state, see software_update_boot().
  * @retval None (this function does not return)
  */
void jump_to_app(void);

/* Commands of the PC software -----------------------------------------------*/

/**
  * @brief  Builds the device information block (GET_INFO command).
  * @param  buffer  Receives BL_INFO_SIZE bytes.
  * @retval Number of bytes written (BL_INFO_SIZE).
  */
uint16_t software_update_get_info(uint8_t *buffer);

/**
  * @brief  Starts an update session (START command).
  *
  *         Payload with BL_AES_ENABLE:
  *           image nonce (11 bytes) | encrypted image header (16) | tag (8)
  *         Payload without encryption:
  *           image header (16 bytes)
  *
  *         After the header has been accepted the installed application is
  *         marked as "being updated" and the application area is erased.
  * @param  payload  Payload of the command. It is decrypted in place.
  * @param  length   Size of the payload in bytes.
  * @retval BL_STATUS_OK, BL_STATUS_BAD_LENGTH, BL_STATUS_AUTH_FAILED,
  *         BL_STATUS_BAD_IMAGE or BL_STATUS_FLASH_ERROR.
  */
bl_status_t software_update_start(uint8_t *payload, uint16_t length);

/**
  * @brief  Programs one record of the image (DATA command).
  *
  *         Payload: record index (uint16, little endian) | data [| tag (8)].
  *         The records must arrive in order, starting with index 1. Every
  *         record except the last one must hold a multiple of 8 bytes. A
  *         repetition of the record that was just programmed is acknowledged
  *         without programming it again, so the PC software can safely repeat
  *         a command whose response was lost.
  * @param  payload     Payload of the command. It is decrypted in place.
  * @param  length      Size of the payload in bytes.
  * @param  next_index  Receives the index of the record expected next.
  * @retval BL_STATUS_OK, BL_STATUS_BAD_STATE, BL_STATUS_BAD_LENGTH,
  *         BL_STATUS_BAD_SEQUENCE, BL_STATUS_AUTH_FAILED or
  *         BL_STATUS_FLASH_ERROR.
  */
bl_status_t software_update_data(uint8_t *payload, uint16_t length, uint16_t *next_index);

/**
  * @brief  Ends the update session (END command): verifies the CRC-32 of the
  *         programmed image and its vector table, then marks the application
  *         as valid.
  * @param  crc32  Receives the CRC-32 computed over the programmed image
  *                (0 if the image is not complete).
  * @retval BL_STATUS_OK, BL_STATUS_BAD_STATE, BL_STATUS_CRC_MISMATCH,
  *         BL_STATUS_BAD_IMAGE or BL_STATUS_FLASH_ERROR.
  */
bl_status_t software_update_finish(uint32_t *crc32);

#ifdef __cplusplus
}
#endif

#endif /* SOFTWARE_UPDATE_H */
