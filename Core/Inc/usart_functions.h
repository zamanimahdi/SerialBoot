/**
  ******************************************************************************
  * @file    usart_functions.h
  * @brief   RS-485 link of the bootloader: framing and command handling.
  *
  *          The PC software is the master of a half duplex link: it sends a
  *          request frame and the bootloader answers with exactly one
  *          response frame. Both directions use the same frame layout:
  *
  *            offset  size  field
  *              0      1    SOF0     start of frame, first byte
  *              1      1    SOF1     start of frame, second byte
  *              2      1    CMD      command code (BL_CMD_xxx)
  *              3      1    SEQ      sequence number chosen by the PC software
  *              4      2    LEN      size of the payload, little endian
  *              6     LEN   PAYLOAD
  *            6+LEN    4    CRC      CRC-32 of CMD..PAYLOAD, little endian
  *
  *          Requests start with 0x5A 0xA5, responses with 0xC3 0x3C, so a
  *          response can never be mistaken for a request (some RS-485
  *          adapters echo what they send). A response repeats the CMD and SEQ
  *          of its request. Production CMD is always 0x7E. Request payload is
  *          AES-SIV with AAD {'Q','3',SEQ}. HELLO contains a random 16-byte
  *          salt only. Its reply returns UID[12], boot number and next index.
  *          Other requests contain salt, those 20 bytes, CMD and payload.
  *          Reply AAD is {'R','3',SEQ, request tag[16]}. Numbers are LE32.
  *          BL_TEST_LEGACY applies only to the original regression fixtures.
  *
  *          A frame with a wrong CRC is ignored without any answer; the PC
  *          software then repeats the request after its timeout.
  *
  *          Commands (payload of the request -> data of the response):
  *            BL_CMD_GET_INFO  -                       -> device information
  *            BL_CMD_START     image header            -> -
  *            BL_CMD_DATA      index + image record    -> next expected index
  *            BL_CMD_END       -                       -> CRC-32 of the image
  *            BL_CMD_RUN_APP   -                       -> - (then resets)
  *          See software_update.h for the exact content of the payloads.
  ******************************************************************************
  */

#ifndef USART_FUNCTIONS_H
#define USART_FUNCTIONS_H

#ifdef __cplusplus
extern "C" {
#endif

#include <stdint.h>

#include "defines.h"
#include "software_update.h"

/* Frame layout --------------------------------------------------------------*/

/** Start of frame of a request (PC software -> bootloader). */
#define BL_FRAME_SOF0_REQUEST       0x5AU
#define BL_FRAME_SOF1_REQUEST       0xA5U

/** Start of frame of a response (bootloader -> PC software). */
#define BL_FRAME_SOF0_RESPONSE      0xC3U
#define BL_FRAME_SOF1_RESPONSE      0x3CU

/** Offsets of the fields of the frame header. */
#define BL_FRAME_OFFSET_CMD         2U
#define BL_FRAME_OFFSET_SEQ         3U
#define BL_FRAME_OFFSET_LEN         4U

/** Size of the frame header (SOF0 .. LEN) and of the CRC that ends a frame. */
#define BL_FRAME_HEADER_SIZE        6U
#define BL_FRAME_CRC_SIZE           4U

/** Largest payload of a request: a DATA command with a full record. */
#define BL_REQ_EXTRA (BL_TEST_LEGACY ? 0U : 53U)
#define BL_RSP_EXTRA (BL_TEST_LEGACY ? 0U : 16U)
#define BL_FRAME_MAX_PAYLOAD (BL_RECORD_INDEX_SIZE + BL_DATA_CHUNK_MAX + BL_IMAGE_TAG_SIZE + BL_REQ_EXTRA)

/** Largest request frame, i.e. the size of the receive buffer. */
#define BL_FRAME_MAX_SIZE           (BL_FRAME_HEADER_SIZE + BL_FRAME_MAX_PAYLOAD + BL_FRAME_CRC_SIZE)

/** Largest payload of a response: the status byte and the device information. */
#define BL_RESPONSE_MAX_PAYLOAD     (1U + BL_INFO_SIZE + BL_RSP_EXTRA)

/* Command codes -------------------------------------------------------------*/

#define BL_CMD_GET_INFO             0x01U   /*!< Read the device information block      */
#define BL_CMD_START                0x02U   /*!< Start an update session                */
#define BL_CMD_DATA                 0x03U   /*!< Program one record of the image        */
#define BL_CMD_END                  0x04U   /*!< Verify the image and mark it valid     */
#define BL_CMD_RUN_APP              0x05U   /*!< Leave the bootloader, start the app    */

/* Exported functions --------------------------------------------------------*/

/**
  * @brief  Prepares the RS-485 link: puts the transceiver in receive mode and
  *         enables the receive interrupt of the UART. The UART itself must
  *         already be configured (bl_uart_init on STM32G0).
  * @retval None
  */
void usart_functions_init(void);

/** Feed one byte in wire order from one ISR or a serialized polling loop.
 * Return immediately. Complete packets are processed only by usart_process().
 * Do not send a new request until the previous response has finished. */
void bl_receive_byte(uint8_t byte);
/** Discard a partial frame after overrun, noise, parity or framing errors. */
void bl_receive_error(void);

/**
  * @brief  Receive interrupt handler. Call it from the interrupt handler of
  *         the UART (USART1_IRQHandler). It collects the bytes of a request
  *         frame; the frame itself is processed later by usart_process().
  * @retval None
  */
void usart_rx_irq_handler(void);

/**
  * @brief  Processes the communication, called from the main loop: when a
  *         complete request frame has been received it checks the CRC,
  *         executes the command and sends the response.
  * @retval None
  */
void usart_process(void);

#ifdef __cplusplus
}
#endif

#endif /* USART_FUNCTIONS_H */
