/**
  ******************************************************************************
  * @file    crc32.h
  * @brief   Standard CRC-32 (the one of zlib, PKZIP, Ethernet and PNG).
  *
  *          Parameters: polynomial 0x04C11DB7, initial value 0xFFFFFFFF,
  *          reflected input and output, final XOR 0xFFFFFFFF. The check value
  *          of the ASCII string "123456789" is 0xCBF43926.
  *
  *          The same value is returned by zlib.crc32() / binascii.crc32() in
  *          Python, which is what the PC software uses.
  *
  *          Two implementations are available, selected by CRC32_USE_HARDWARE:
  *            1: the CRC calculation unit of the STM32 (STM32G0, F0, L0, L4,
  *               G4, H7, ... - every series whose CRC unit can reverse its
  *               input and output data). Fast and needs no table.
  *            0: portable software implementation with a 64-byte table. Works
  *               on every microcontroller and on a PC.
  *
  *          The functions are not reentrant: do not use them in an interrupt
  *          handler while the main program may be computing a CRC.
  ******************************************************************************
  */

#ifndef CRC32_H
#define CRC32_H

#ifdef __cplusplus
extern "C" {
#endif

#include <stdint.h>

/** 1: use the CRC unit of the STM32, 0: use the software implementation. */
#ifndef CRC32_USE_HARDWARE
#define CRC32_USE_HARDWARE      1
#endif

/**
  * @brief  Prepares the CRC calculation. With the hardware implementation it
  *         enables the clock of the CRC unit; call it once before any other
  *         function of this file.
  * @retval None
  */
void crc32_init(void);

/**
  * @brief  Returns the CRC unit to its reset state and stops its clock (does
  *         nothing with the software implementation).
  * @retval None
  */
void crc32_deinit(void);

/**
  * @brief  Computes the CRC-32 of a block of data in one call.
  * @param  data  Data to check (may be NULL when @p size is 0).
  * @param  size  Number of bytes.
  * @retval The CRC-32 of the data.
  */
uint32_t crc32_calculate(const uint8_t *data, uint32_t size);

/**
  * @brief  Starts the CRC-32 of data that is supplied in several pieces:
  *         crc32_start(), crc32_update() as often as needed, crc32_finish().
  * @retval None
  */
void crc32_start(void);

/**
  * @brief  Adds a piece of data to the CRC-32 started with crc32_start().
  * @param  data  Data to add (may be NULL when @p size is 0).
  * @param  size  Number of bytes.
  * @retval None
  */
void crc32_update(const uint8_t *data, uint32_t size);

/**
  * @brief  Ends the calculation started with crc32_start().
  * @retval The CRC-32 of all the data passed to crc32_update().
  */
uint32_t crc32_finish(void);

#ifdef __cplusplus
}
#endif

#endif /* CRC32_H */
