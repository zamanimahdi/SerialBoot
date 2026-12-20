/** @file bl_stm32g0.c Reference implementation of bl_port.h for STM32G030. */
#include "defines.h"
#include "bl_port.h"
#include "bl_epoch.h"
#include "boot_request.h"
#include "usart_functions.h"
#include "write_flash_g0.h"
#include <string.h>

_Static_assert(BL_FLASH_PAGE_SIZE == FLASH_G0_PAGE_SIZE, "Incorrect G0 erase size");
uint32_t bl_millis(void) { return uwTick; }
uint32_t bl_lock(void)
{
  uint32_t state = __get_PRIMASK();
  __disable_irq();
  return state;
}
void bl_unlock(uint32_t state) { __set_PRIMASK(state); }
void bl_watchdog(void) { BL_WATCHDOG_RELOAD(); }
void bl_indicator(bool on) { if (on) BL_LED_ON(); else BL_LED_OFF(); }
void bl_uid(uint8_t out[12]) { memcpy(out, (const void *)UID_BASE, 12); }
uint32_t bl_request(void)
{
  uint32_t value = boot_request_take();
  return value == BOOT_REQUEST_ENTER_BOOTLOADER ? 1U :
         value == BOOT_REQUEST_START_APPLICATION ? 2U : 0U;
}
void bl_restart_app(void)
{
  __disable_irq();
  boot_request_write(BOOT_REQUEST_START_APPLICATION);
  NVIC_SystemReset();
}
bool bl_erase(uint32_t address)
{
  return flash_g0_erase(address, BL_FLASH_PAGE_SIZE) == FLASH_G0_OK;
}
bool bl_write(uint32_t address, const uint8_t *data, uint32_t n)
{
  return flash_g0_write(address, data, n) == FLASH_G0_OK;
}

void jump_to_app(void)
{
  const uint32_t *vectors        = (const uint32_t *)BL_APP_ADDRESS;
  uint32_t        stack_pointer  = vectors[0];
  void          (*reset_handler)(void) = (void (*)(void))vectors[1];

  /* Leave nothing behind that could fire in the application: stop the tick
     timer and disable / clear every interrupt. (After software_update_boot()
     nothing is enabled anyway; this makes the function safe on its own.) */
  __disable_irq();
  SysTick->CTRL = 0U;
  SysTick->LOAD = 0U;
  SysTick->VAL  = 0U;
  NVIC->ICER[0] = 0xFFFFFFFFUL;
  NVIC->ICPR[0] = 0xFFFFFFFFUL;
  SCB->ICSR     = SCB_ICSR_PENDSTCLR_Msk | SCB_ICSR_PENDSVCLR_Msk;

  /* From now on exceptions use the vector table of the application */
  SCB->VTOR = BL_APP_ADDRESS;
#if !BL_TEST_LEGACY
  /* The application linker reserves this word just below the request mailbox. */
  *(volatile uint32_t *)(BOOT_REQUEST_ADDRESS - 4U) = bl_epoch;
#endif

  /* Same interrupt state as after a reset: globally enabled, none active */
  __enable_irq();

  /* Load the stack pointer of the application and enter its reset handler.
     No local variable may be used after the stack pointer has changed. */
  __set_MSP(stack_pointer);
  reset_handler();

  /* The reset handler of an application never returns */
  for (;;)
  {
  }
}

void bl_listen(void)
{
  BL_RS485_RX_MODE();
  LL_USART_EnableIT_RXNE_RXFNE(BL_UART);
}

void bl_send(const uint8_t *data, uint16_t size)
{
  uint16_t i;
  uint32_t start = bl_millis();

  /* Take the bus and give the transceiver time to switch */
  BL_RS485_TX_MODE();
  BL_DELAY_MS(BL_RS485_TX_ENABLE_DELAY_MS);

  for (i = 0U; i < size; i++)
  {
    while (LL_USART_IsActiveFlag_TXE_TXFNF(BL_UART) == 0U)
    {
      if (bl_millis() - start > 1000U) goto release;
    }
    LL_USART_TransmitData8(BL_UART, data[i]);
  }

  /* Wait until the stop bit of the last byte has left the shift register,
     then release the bus */
  while (LL_USART_IsActiveFlag_TC(BL_UART) == 0U)
  {
    if (bl_millis() - start > 1000U) break;
  }
release:
  BL_DELAY_MS(BL_RS485_TX_DISABLE_DELAY_MS);
  BL_RS485_RX_MODE();
}

/** Reception errors of the UART: parity, framing, noise and overrun. */
#define USART_RX_ERROR_FLAGS        (USART_ISR_PE | USART_ISR_FE | USART_ISR_NE | USART_ISR_ORE)

/** Bits of the interrupt flag clear register that clear the errors above. */
#define USART_RX_ERROR_CLEAR        (USART_ICR_PECF | USART_ICR_FECF | USART_ICR_NECF | USART_ICR_ORECF)


void usart_rx_irq_handler(void)
{
  uint32_t flags = READ_REG(BL_UART->ISR);

  if ((flags & USART_ISR_RXNE_RXFNE) != 0U)
  {
    /* Reading the data register clears the "data received" flag */
    uint8_t byte = LL_USART_ReceiveData8(BL_UART);

    if ((flags & USART_RX_ERROR_FLAGS) == 0U)
    {
      bl_receive_byte(byte);
    }
  }

  if ((flags & USART_RX_ERROR_FLAGS) != 0U)
  {
    /* A byte was damaged or lost: the frame being received is useless. The
       flags must be cleared, an overrun would otherwise retrigger the
       interrupt for ever. */
    WRITE_REG(BL_UART->ICR, USART_RX_ERROR_CLEAR);

    bl_receive_error();
  }
}
