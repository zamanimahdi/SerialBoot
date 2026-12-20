/**
  ******************************************************************************
  * @file    little_endian.h
  * @brief   Reads and writes little endian integers in byte buffers.
  *
  *          Every multi-byte field of the update protocol is little endian.
  *          These helpers work byte by byte, so they do not depend on the
  *          alignment of the buffer nor on the byte order of the processor.
  ******************************************************************************
  */

#ifndef LITTLE_ENDIAN_H
#define LITTLE_ENDIAN_H

#ifdef __cplusplus
extern "C" {
#endif

#include <stdint.h>

/**
  * @brief  Reads a 16-bit little endian value.
  * @param  buffer  Points to the 2 bytes of the value.
  * @retval The value.
  */
static inline uint16_t get_le16(const uint8_t *buffer)
{
  return (uint16_t)((uint16_t)buffer[0] | ((uint16_t)buffer[1] << 8));
}

/**
  * @brief  Reads a 32-bit little endian value.
  * @param  buffer  Points to the 4 bytes of the value.
  * @retval The value.
  */
static inline uint32_t get_le32(const uint8_t *buffer)
{
  return (uint32_t)buffer[0] | ((uint32_t)buffer[1] << 8) | ((uint32_t)buffer[2] << 16) | ((uint32_t)buffer[3] << 24);
}

/**
  * @brief  Writes a 16-bit value in little endian order.
  * @param  buffer  Receives the 2 bytes of the value.
  * @param  value   Value to write.
  * @retval None
  */
static inline void put_le16(uint8_t *buffer, uint16_t value)
{
  buffer[0] = (uint8_t)value;
  buffer[1] = (uint8_t)(value >> 8);
}

/**
  * @brief  Writes a 32-bit value in little endian order.
  * @param  buffer  Receives the 4 bytes of the value.
  * @param  value   Value to write.
  * @retval None
  */
static inline void put_le32(uint8_t *buffer, uint32_t value)
{
  buffer[0] = (uint8_t)value;
  buffer[1] = (uint8_t)(value >> 8);
  buffer[2] = (uint8_t)(value >> 16);
  buffer[3] = (uint8_t)(value >> 24);
}

#ifdef __cplusplus
}
#endif

#endif /* LITTLE_ENDIAN_H */
