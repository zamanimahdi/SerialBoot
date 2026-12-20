/**
  ******************************************************************************
  * @file    write_flash_g0.c
  * @brief   Driver for the embedded Flash memory of the STM32G0 series.
  ******************************************************************************
  */

#include "write_flash_g0.h"

#include <string.h>

#include "main.h"   /* CMSIS device header: FLASH registers, FLASH_BASE, FLASH_SIZE */

/* Private constants ---------------------------------------------------------*/

/** Key sequence that unlocks the Flash control register (FLASH_CR). */
#define FLASH_G0_KEY1               0x45670123UL
#define FLASH_G0_KEY2               0xCDEF89ABUL

/** Error flags that an erase or a program operation can raise. */
#define FLASH_G0_OPERATION_ERRORS   (FLASH_SR_OPERR  | FLASH_SR_PROGERR | FLASH_SR_WRPERR | \
                                     FLASH_SR_PGAERR | FLASH_SR_SIZERR  | FLASH_SR_PGSERR | \
                                     FLASH_SR_MISERR | FLASH_SR_FASTERR)

/**
  * Flags cleared before an operation starts. A flag left over from an earlier
  * operation would make the next one fail with PGSERR. OPTVERR is included
  * because some devices leave the factory with this flag set.
  */
#define FLASH_G0_CLEAR_FLAGS        (FLASH_G0_OPERATION_ERRORS | FLASH_SR_OPTVERR | FLASH_SR_EOP)

/**
  * Upper limit of the busy wait loop. A page erase takes 40 ms at most; the
  * limit corresponds to several hundred milliseconds at 64 MHz and only
  * prevents an endless loop if the Flash controller misbehaves.
  */
#define FLASH_G0_WAIT_LOOPS         2000000UL

/** Content of an erased 32-bit word. */
#define FLASH_G0_ERASED_WORD        0xFFFFFFFFUL

/* Private variables ---------------------------------------------------------*/

/** Error flags of the last failed operation, see flash_g0_error_flags(). */
static uint32_t s_error_flags;

/* Private functions ---------------------------------------------------------*/

/**
  * @brief  Checks that an address range lies inside the Flash memory.
  * @param  address  Start of the range.
  * @param  size     Size of the range in bytes.
  * @retval true if the whole range is inside the Flash.
  */
static bool flash_range_is_valid(uint32_t address, uint32_t size)
{
  uint32_t flash_size = FLASH_SIZE;

  if ((address < FLASH_BASE) || (size > flash_size))
  {
    return false;
  }

  return (address - FLASH_BASE) <= (flash_size - size);
}

/**
  * @brief  Waits until the Flash has finished its current operation.
  * @retval FLASH_G0_OK or FLASH_G0_ERROR_TIMEOUT.
  */
static flash_g0_status_t flash_wait_ready(void)
{
  uint32_t loops = FLASH_G0_WAIT_LOOPS;

  /* BSY1: an operation is running, CFGBSY: the programming buffer is in use */
  while ((FLASH->SR & (FLASH_SR_BSY1 | FLASH_SR_CFGBSY)) != 0U)
  {
    loops--;
    if (loops == 0U)
    {
      return FLASH_G0_ERROR_TIMEOUT;
    }
  }

  return FLASH_G0_OK;
}

/**
  * @brief  Reports and clears the error flags raised by the last operation.
  * @retval FLASH_G0_OK or FLASH_G0_ERROR_OPERATION.
  */
static flash_g0_status_t flash_check_errors(void)
{
  uint32_t errors = FLASH->SR & FLASH_G0_OPERATION_ERRORS;

  if (errors != 0U)
  {
    s_error_flags = errors;
    FLASH->SR = errors;   /* the flags are cleared by writing 1 */
    return FLASH_G0_ERROR_OPERATION;
  }

  return FLASH_G0_OK;
}

/**
  * @brief  Prepares the Flash for an erase or a program operation: waits for
  *         the end of a running operation, unlocks the control register and
  *         clears the flags of earlier operations.
  * @retval FLASH_G0_OK or an error code.
  */
static flash_g0_status_t flash_begin(void)
{
  flash_g0_status_t status = flash_wait_ready();

  if (status != FLASH_G0_OK)
  {
    return status;
  }

  /* The keys must only be written while the register is locked: a key
     sequence written to an unlocked register locks it until the next reset */
  if ((FLASH->CR & FLASH_CR_LOCK) != 0U)
  {
    FLASH->KEYR = FLASH_G0_KEY1;
    FLASH->KEYR = FLASH_G0_KEY2;

    if ((FLASH->CR & FLASH_CR_LOCK) != 0U)
    {
      return FLASH_G0_ERROR_LOCKED;
    }
  }

  FLASH->SR = FLASH_G0_CLEAR_FLAGS;
  return FLASH_G0_OK;
}

/**
  * @brief  Locks the Flash control register again.
  * @retval None
  */
static void flash_end(void)
{
  FLASH->CR |= FLASH_CR_LOCK;
}

/* Exported functions --------------------------------------------------------*/

flash_g0_status_t flash_g0_erase_page(uint32_t page)
{
  flash_g0_status_t status;

  if (page >= (FLASH_SIZE / FLASH_G0_PAGE_SIZE))
  {
    return FLASH_G0_ERROR_PARAM;
  }

  status = flash_begin();
  if (status == FLASH_G0_OK)
  {
    /* Select the page (the PNB field must be replaced, not ORed into) and
       start the erase */
    FLASH->CR = (FLASH->CR & ~FLASH_CR_PNB) | (page << FLASH_CR_PNB_Pos) | FLASH_CR_PER | FLASH_CR_STRT;

    status = flash_wait_ready();
    FLASH->CR &= ~(FLASH_CR_PER | FLASH_CR_PNB);

    if (status == FLASH_G0_OK)
    {
      status = flash_check_errors();
    }
  }
  flash_end();

  if ((status == FLASH_G0_OK) && !flash_g0_is_erased(FLASH_BASE + (page * FLASH_G0_PAGE_SIZE), FLASH_G0_PAGE_SIZE))
  {
    status = FLASH_G0_ERROR_VERIFY;
  }

  return status;
}

flash_g0_status_t flash_g0_erase(uint32_t address, uint32_t size)
{
  flash_g0_status_t status = FLASH_G0_OK;
  uint32_t          page;
  uint32_t          page_count;

  if ((size == 0U) || !flash_range_is_valid(address, size) || ((address % FLASH_G0_PAGE_SIZE) != 0U))
  {
    return FLASH_G0_ERROR_PARAM;
  }

  page       = (address - FLASH_BASE) / FLASH_G0_PAGE_SIZE;
  page_count = (size + FLASH_G0_PAGE_SIZE - 1U) / FLASH_G0_PAGE_SIZE;

  while ((page_count != 0U) && (status == FLASH_G0_OK))
  {
    status = flash_g0_erase_page(page);
    page++;
    page_count--;
  }

  return status;
}

flash_g0_status_t flash_g0_write(uint32_t address, const uint8_t *data, uint32_t size)
{
  flash_g0_status_t status;
  uint32_t          offset;

  if (!flash_range_is_valid(address, size) || ((address % FLASH_G0_DOUBLE_WORD_SIZE) != 0U))
  {
    return FLASH_G0_ERROR_PARAM;
  }
  if (size == 0U)
  {
    return FLASH_G0_OK;
  }

  status = flash_begin();
  if (status == FLASH_G0_OK)
  {
    FLASH->CR |= FLASH_CR_PG;

    for (offset = 0U; (offset < size) && (status == FLASH_G0_OK); offset += FLASH_G0_DOUBLE_WORD_SIZE)
    {
      uint32_t words[2] = { FLASH_G0_ERASED_WORD, FLASH_G0_ERASED_WORD };
      uint32_t count    = size - offset;
      uint32_t primask;

      /* Assemble the double word byte by byte: the source needs no alignment
         and a short last piece is completed with 0xFF */
      if (count > FLASH_G0_DOUBLE_WORD_SIZE)
      {
        count = FLASH_G0_DOUBLE_WORD_SIZE;
      }
      memcpy(words, &data[offset], count);

      /* An all-0xFF double word is what the erased Flash already contains */
      if ((words[0] == FLASH_G0_ERASED_WORD) && (words[1] == FLASH_G0_ERASED_WORD))
      {
        continue;
      }

      /* The two words must reach the Flash one right after the other; the
         barrier keeps the compiler and the CPU from merging or reordering
         them (same sequence as the STM32 HAL) */
      primask = __get_PRIMASK();
      __disable_irq();
      *(volatile uint32_t *)(address + offset) = words[0];
      __ISB();
      *(volatile uint32_t *)(address + offset + 4U) = words[1];
      __set_PRIMASK(primask);

      status = flash_wait_ready();
      if (status == FLASH_G0_OK)
      {
        status = flash_check_errors();
      }
    }

    FLASH->CR &= ~FLASH_CR_PG;
  }
  flash_end();

  if ((status == FLASH_G0_OK) && (memcmp((const void *)address, data, size) != 0))
  {
    status = FLASH_G0_ERROR_VERIFY;
  }

  return status;
}

bool flash_g0_is_erased(uint32_t address, uint32_t size)
{
  const uint8_t *flash = (const uint8_t *)address;

  while (size != 0U)
  {
    if (*flash != 0xFFU)
    {
      return false;
    }
    flash++;
    size--;
  }

  return true;
}

uint32_t flash_g0_error_flags(void)
{
  return s_error_flags;
}
