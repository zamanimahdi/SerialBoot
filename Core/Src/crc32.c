/**
  ******************************************************************************
  * @file    crc32.c
  * @brief   Standard CRC-32 (zlib / PKZIP / Ethernet), computed by the CRC unit
  *          of the STM32 or by a portable software implementation.
  ******************************************************************************
  */

#include "crc32.h"

/** Initial value and final XOR of the standard CRC-32. */
#define CRC32_INITIAL_VALUE     0xFFFFFFFFUL
#define CRC32_FINAL_XOR         0xFFFFFFFFUL

#if CRC32_USE_HARDWARE

/* ---------------------------------------------------------------------------*/
/* Hardware implementation: CRC calculation unit of the STM32                 */
/* ---------------------------------------------------------------------------*/

#include "main.h"   /* CMSIS device header: CRC and RCC registers */

/** Polynomial of the standard CRC-32 (in the normal, not reflected, notation). */
#define CRC32_POLYNOMIAL        0x04C11DB7UL

void crc32_init(void)
{
  volatile uint32_t dummy;

  /* Clock of the CRC unit. The read back gives the clock the two cycles it
     needs to become active before the first register access. */
  RCC->AHBENR |= RCC_AHBENR_CRCEN;
  dummy = RCC->AHBENR;
  (void)dummy;
}

void crc32_deinit(void)
{
  /* Back to the reset state: pulse the peripheral reset, then stop the clock */
  RCC->AHBRSTR |= RCC_AHBRSTR_CRCRST;
  RCC->AHBRSTR &= ~RCC_AHBRSTR_CRCRST;
  RCC->AHBENR  &= ~RCC_AHBENR_CRCEN;
}

void crc32_start(void)
{
  /* The whole configuration is written every time, so the result does not
     depend on how other code (e.g. MX_CRC_Init) left the CRC unit:
       - 32-bit polynomial 0x04C11DB7, initial value 0xFFFFFFFF,
       - REV_IN  = 01: the bits of every input byte are reversed,
       - REV_OUT = 1 : the bits of the result are reversed,
       - RESET       : loads the initial value into the data register. */
  CRC->INIT = CRC32_INITIAL_VALUE;
  CRC->POL  = CRC32_POLYNOMIAL;
  CRC->CR   = CRC_CR_REV_IN_0 | CRC_CR_REV_OUT | CRC_CR_RESET;
}

void crc32_update(const uint8_t *data, uint32_t size)
{
  /* A byte wide write access makes the CRC unit process exactly one byte */
  volatile uint8_t *data_register = (volatile uint8_t *)&CRC->DR;

  while (size != 0U)
  {
    *data_register = *data;
    data++;
    size--;
  }
}

uint32_t crc32_finish(void)
{
  return CRC->DR ^ CRC32_FINAL_XOR;
}

#else /* CRC32_USE_HARDWARE */

/* ---------------------------------------------------------------------------*/
/* Software implementation: 4 bits at a time with a 16-entry table            */
/* ---------------------------------------------------------------------------*/

/** CRC of the 16 possible 4-bit values (reflected polynomial 0xEDB88320). */
static const uint32_t s_crc32_table[16] =
{
  0x00000000UL, 0x1DB71064UL, 0x3B6E20C8UL, 0x26D930ACUL,
  0x76DC4190UL, 0x6B6B51F4UL, 0x4DB26158UL, 0x5005713CUL,
  0xEDB88320UL, 0xF00F9344UL, 0xD6D6A3E8UL, 0xCB61B38CUL,
  0x9B64C2B0UL, 0x86D3D2D4UL, 0xA00AE278UL, 0xBDBDF21CUL
};

/** Running CRC value between crc32_start() and crc32_finish(). */
static uint32_t s_crc32_value;

void crc32_init(void)
{
  /* Nothing to prepare */
}

void crc32_deinit(void)
{
  /* Nothing to release */
}

void crc32_start(void)
{
  s_crc32_value = CRC32_INITIAL_VALUE;
}

void crc32_update(const uint8_t *data, uint32_t size)
{
  uint32_t crc = s_crc32_value;

  while (size != 0U)
  {
    crc ^= *data;
    crc  = (crc >> 4) ^ s_crc32_table[crc & 0x0FU];   /* low nibble  */
    crc  = (crc >> 4) ^ s_crc32_table[crc & 0x0FU];   /* high nibble */
    data++;
    size--;
  }

  s_crc32_value = crc;
}

uint32_t crc32_finish(void)
{
  return s_crc32_value ^ CRC32_FINAL_XOR;
}

#endif /* CRC32_USE_HARDWARE */

/* ---------------------------------------------------------------------------*/
/* Common part                                                                */
/* ---------------------------------------------------------------------------*/

uint32_t crc32_calculate(const uint8_t *data, uint32_t size)
{
  crc32_start();
  crc32_update(data, size);
  return crc32_finish();
}
