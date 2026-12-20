/** @file main.c Standalone UART service example at 0x08004000.
 * PA11 toggles every 500 ms. Hold PA0 low to authorize an authenticated
 * wake request. The demo has no actuators. Substitute your own safety gate.
 */
#include "defines.h"
#include "example_app.h"
#include "gpio.h"
#include "usart.h"

static volatile uint32_t ticks __attribute__((section(".data.ticks"))) = 1U;

/** 1 kHz heartbeat. The UART is polled from foreground code. */
void SysTick_Handler(void) { ++ticks; }

/** Halt on clock or UART setup failure. */
void Error_Handler(void)
{
    __disable_irq();
    for (;;) {}
}

void service_send(const uint8_t *bytes, size_t count)
{
    uint32_t start = ticks;
    BL_RS485_TX_MODE();
#if BL_RS485
    LL_mDelay(BL_RS485_TX_ENABLE_DELAY_MS);
#endif
    for (size_t i = 0; i < count; ++i) {
        while (!LL_USART_IsActiveFlag_TXE_TXFNF(BL_UART))
            if (ticks - start > 1000U) goto release;
        LL_USART_TransmitData8(BL_UART, bytes[i]);
    }
    while (!LL_USART_IsActiveFlag_TC(BL_UART))
        if (ticks - start > 1000U) break;
release:
#if BL_RS485
    LL_mDelay(BL_RS485_TX_DISABLE_DELAY_MS);
#endif
    BL_RS485_RX_MODE();
}

/** Initialize the board at 64 MHz and process the selected UART. */
int main(void)
{
    SCB->VTOR = BL_APP_ADDRESS;
    SystemClock_Config();
    SET_BIT(SysTick->CTRL, SysTick_CTRL_TICKINT_Msk);
    MX_GPIO_Init();
    LL_GPIO_SetPinMode(GPIOA, LL_GPIO_PIN_0, LL_GPIO_MODE_INPUT);
    LL_GPIO_SetPinPull(GPIOA, LL_GPIO_PIN_0, LL_GPIO_PULL_UP);
    bl_uart_init();
    service_init();
    uint32_t last = ticks;
    for (;;) {
        BL_WATCHDOG_RELOAD();
        if (ticks - last >= 500U) {
            last = ticks;
            LL_GPIO_TogglePin(LED_GPIO_Port, LED_Pin);
        }
        uint32_t status = BL_UART->ISR;
        if (status & (USART_ISR_ORE | USART_ISR_FE | USART_ISR_NE | USART_ISR_PE)) {
            if (status & USART_ISR_RXNE_RXFNE) (void)LL_USART_ReceiveData8(BL_UART);
            BL_UART->ICR = USART_ICR_ORECF | USART_ICR_FECF | USART_ICR_NECF | USART_ICR_PECF;
            service_error();
        } else if (status & USART_ISR_RXNE_RXFNE) {
            uint8_t byte = LL_USART_ReceiveData8(BL_UART);
            bool enabled = !LL_GPIO_IsInputPinSet(GPIOA, LL_GPIO_PIN_0);
            service_rx(&byte, 1, ticks, enabled);
        }
    }
}
