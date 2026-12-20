/**
  ******************************************************************************
  * @file    write_flash_g0.h
  * @brief   Driver for the embedded Flash memory of the STM32G0 series.
  *
  *          Erases pages and programs data by direct register access, without
  *          the STM32 HAL. The sequences follow the reference manual RM0454
  *          (section "FLASH main memory erase / programming sequences").
  *
  *          Properties of the STM32G0 Flash that shape this interface:
  *            - it is erased page by page (2 KB), an erased byte reads 0xFF;
  *            - it is programmed in double words of 64 bits, so data must be
  *              written at an address that is a multiple of 8;
  *            - a double word can be programmed only once after an erase;
  *            - while an erase or a program operation is running the CPU is
  *              stalled (about 22 ms per page erase, 85 us per double word),
  *              so interrupts are served late during these operations.
  *
  *          Every function unlocks the Flash for the duration of the operation
  *          and locks it again before it returns.
  ******************************************************************************
  */

#ifndef WRITE_FLASH_G0_H
#define WRITE_FLASH_G0_H

#ifdef __cplusplus
extern "C" {
#endif

#include <stdbool.h>
#include <stdint.h>

/** Size of one Flash page in bytes. */
#define FLASH_G0_PAGE_SIZE          0x800UL

/** Size of the programming unit (one double word) in bytes. */
#define FLASH_G0_DOUBLE_WORD_SIZE   8UL

/**
  * @brief Result of a Flash operation.
  */
typedef enum
{
  FLASH_G0_OK = 0,            /*!< The operation succeeded                                  */
  FLASH_G0_ERROR_PARAM,       /*!< Address or size outside the Flash, or badly aligned      */
  FLASH_G0_ERROR_LOCKED,      /*!< The Flash control register could not be unlocked         */
  FLASH_G0_ERROR_TIMEOUT,     /*!< The Flash stayed busy for too long                       */
  FLASH_G0_ERROR_OPERATION,   /*!< The Flash reported an error, see flash_g0_error_flags()  */
  FLASH_G0_ERROR_VERIFY       /*!< The content read back differs from what was requested    */
} flash_g0_status_t;

/**
  * @brief  Erases one Flash page and checks that it is blank afterwards.
  * @param  page  Page number, counted from the start of the Flash (page 0 is
  *               at 0x08000000).
  * @retval FLASH_G0_OK or an error code.
  */
flash_g0_status_t flash_g0_erase_page(uint32_t page);

/**
  * @brief  Erases every page of an address range.
  * @param  address  Start of the range. Must be the first address of a page.
  * @param  size     Size of the range in bytes. It is rounded up to a whole
  *                  number of pages.
  * @retval FLASH_G0_OK or an error code. The erase stops at the first page
  *         that fails.
  */
flash_g0_status_t flash_g0_erase(uint32_t address, uint32_t size);

/**
  * @brief  Programs a block of data and compares the Flash with it afterwards.
  *
  *         The target area must have been erased. If @p size is not a multiple
  *         of 8 the last double word is completed with 0xFF. Double words that
  *         consist of 0xFF only are skipped, which leaves them erased.
  * @param  address  Destination. Must be a multiple of 8.
  * @param  data     Data to program. No alignment is required.
  * @param  size     Number of bytes.
  * @retval FLASH_G0_OK or an error code.
  */
flash_g0_status_t flash_g0_write(uint32_t address, const uint8_t *data, uint32_t size);

/**
  * @brief  Checks whether an address range is erased (all bytes are 0xFF).
  * @param  address  Start of the range.
  * @param  size     Size of the range in bytes.
  * @retval true if every byte of the range reads 0xFF.
  */
bool flash_g0_is_erased(uint32_t address, uint32_t size);

/**
  * @brief  Returns the error flags (FLASH_SR_xxxERR bits) that the Flash
  *         raised during the last operation that ended with
  *         FLASH_G0_ERROR_OPERATION. Meant as a debugging aid.
  * @retval Error bits of the Flash status register, 0 if none was recorded.
  */
uint32_t flash_g0_error_flags(void);

#ifdef __cplusplus
}
#endif

#endif /* WRITE_FLASH_G0_H */
