/* USER CODE BEGIN Header */
/**
  ******************************************************************************
  * @file    usart.c
  * @brief   This file provides code for the configuration
  *          of the USART instances.
  ******************************************************************************
  * @attention
  *
  * Copyright (c) 2023 STMicroelectronics.
  * All rights reserved.
  *
  * This software is licensed under terms that can be found in the LICENSE file
  * in the root directory of this software component.
  * If no LICENSE file comes with this software, it is provided AS-IS.
  *
  ******************************************************************************
  */
/* USER CODE END Header */
/* Includes ------------------------------------------------------------------*/
#include "usart.h"

/* USER CODE BEGIN 0 */

/* USER CODE END 0 */

#include "defines.h"

/** Configure TX/RX pins, peripheral clock, format and RX interrupt for BL_UART_PORT. */
void bl_uart_init(void)
{
  LL_USART_InitTypeDef uart = {0};
  LL_GPIO_InitTypeDef gpio = {0};
#if BL_UART_PORT == 1
  LL_RCC_SetUSARTClockSource(LL_RCC_USART1_CLKSOURCE_PCLK1);
  LL_APB2_GRP1_EnableClock(LL_APB2_GRP1_PERIPH_USART1);
  LL_IOP_GRP1_EnableClock(LL_IOP_GRP1_PERIPH_GPIOB);
#else
  LL_APB1_GRP1_EnableClock(LL_APB1_GRP1_PERIPH_USART2);
  LL_IOP_GRP1_EnableClock(LL_IOP_GRP1_PERIPH_GPIOA);
#endif
  gpio.Pin = BL_PINS;
  gpio.Mode = LL_GPIO_MODE_ALTERNATE;
  gpio.Speed = LL_GPIO_SPEED_FREQ_HIGH;
  gpio.OutputType = LL_GPIO_OUTPUT_PUSHPULL;
  gpio.Pull = LL_GPIO_PULL_NO;
  gpio.Alternate = BL_AF;
  LL_GPIO_Init(BL_GPIO, &gpio);
  NVIC_SetPriority(BL_IRQ, 0);
  NVIC_EnableIRQ(BL_IRQ);
  uart.PrescalerValue = LL_USART_PRESCALER_DIV1;
  uart.BaudRate = BL_BAUD;
  uart.DataWidth = BL_PARITY ? LL_USART_DATAWIDTH_9B : LL_USART_DATAWIDTH_8B;
  uart.StopBits = BL_STOP_BITS == 2 ? LL_USART_STOPBITS_2 : LL_USART_STOPBITS_1;
  uart.Parity = BL_PARITY == 0 ? LL_USART_PARITY_NONE :
                (BL_PARITY == 1 ? LL_USART_PARITY_EVEN : LL_USART_PARITY_ODD);
  uart.TransferDirection = LL_USART_DIRECTION_TX_RX;
  uart.HardwareFlowControl = LL_USART_HWCONTROL_NONE;
  uart.OverSampling = LL_USART_OVERSAMPLING_16;
  if (LL_USART_Init(BL_UART, &uart) != SUCCESS) Error_Handler();
  LL_USART_DisableFIFO(BL_UART);
  LL_USART_ConfigAsyncMode(BL_UART);
  LL_USART_Enable(BL_UART);
  while (!LL_USART_IsActiveFlag_TEACK(BL_UART) || !LL_USART_IsActiveFlag_REACK(BL_UART)) {}
}
