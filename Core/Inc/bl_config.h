/** @file bl_config.h STM32G030 board profile. Override with compiler definitions. */
#ifndef BL_CONFIG_H
#define BL_CONFIG_H
#ifndef BL_UART_PORT
#define BL_UART_PORT 1
#endif
#ifndef BL_BAUD
#define BL_BAUD 57600U
#endif
/** Parity 0 = none, 1 = even, 2 = odd. Always eight data bits. */
#ifndef BL_PARITY
#define BL_PARITY 1
#endif
#ifndef BL_STOP_BITS
#define BL_STOP_BITS 1
#endif
/** Set to 0 for full-duplex TTL UART with no direction pin. */
#ifndef BL_RS485
#define BL_RS485 1
#endif
#if BL_UART_PORT == 1
#define BL_UART USART1
#define BL_IRQ USART1_IRQn
#define BL_HANDLER USART1_IRQHandler
#define BL_GPIO GPIOB
#define BL_PINS (LL_GPIO_PIN_6 | LL_GPIO_PIN_7)
#define BL_AF LL_GPIO_AF_0
#elif BL_UART_PORT == 2
#define BL_UART USART2
#define BL_IRQ USART2_IRQn
#define BL_HANDLER USART2_IRQHandler
#define BL_GPIO GPIOA
#define BL_PINS (LL_GPIO_PIN_2 | LL_GPIO_PIN_3)
#define BL_AF LL_GPIO_AF_1
#else
#error "BL_UART_PORT must be 1 or 2"
#endif
#if BL_BAUD < 1200 || BL_BAUD > 1000000 || BL_PARITY < 0 || BL_PARITY > 2 || (BL_STOP_BITS != 1 && BL_STOP_BITS != 2)
#error "Invalid UART settings"
#endif
/** Legacy protocol is for regression fixtures only. */
#ifndef BL_TEST_LEGACY
#define BL_TEST_LEGACY 0
#endif
#if !BL_TEST_LEGACY && (!BL_AES_ENABLE || BL_ALLOW_UNVERIFIED_APP)
#error "Production requires encrypted images and verified applications"
#endif
#endif
