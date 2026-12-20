/**
  ******************************************************************************
  * @file    usart_functions.c
  * @brief   RS-485 link of the bootloader: framing and command handling.
  *
  *          Reception is split in two parts:
  *            - usart_rx_irq_handler() runs in the UART interrupt. It only
  *              recognises the start of a frame, stores the bytes and counts
  *              them until the frame is complete.
  *            - usart_process() runs in the main loop. It checks the CRC of
  *              the complete frame, executes the command (which may take
  *              tens of milliseconds while the Flash is erased or programmed)
  *              and transmits the response.
  *          While a frame is being processed the receiver ignores everything,
  *          so the buffer cannot change under the command handlers.
  ******************************************************************************
  */

#include "usart_functions.h"

#include <stdbool.h>
#include <string.h>
#if !BL_TEST_LEGACY
#include "bl_siv.h"
#include "bl_epoch.h"
#include "link_key.h"
static uint32_t next_request;
static uint8_t last_tag[16];
static uint8_t last_reply[BL_RESPONSE_MAX_PAYLOAD];
static uint16_t last_size;
static const uint8_t link_key[] = BL_LINK_KEY;
_Static_assert(sizeof(link_key) == 32, "Expected 32-byte AES-SIV key");
#endif

#include "crc32.h"
#include "bl_port.h"
#include "little_endian.h"

/* Private constants ---------------------------------------------------------*/

/* Private types -------------------------------------------------------------*/

/**
  * @brief State of the frame receiver. Shared between the UART interrupt and
  *        the main loop.
  */
typedef struct
{
  volatile uint32_t last_byte_tick;             /*!< Time of the last received byte            */
  volatile uint16_t count;                      /*!< Number of bytes stored in the buffer      */
  volatile uint16_t expected;                   /*!< Size of the frame, known after its header */
  volatile uint8_t  ready;                      /*!< 1: a complete frame waits to be processed */
  uint8_t           buffer[BL_FRAME_MAX_SIZE];  /*!< The frame being received                  */
} usart_receiver_t;

/* Private variables ---------------------------------------------------------*/

/** The frame receiver. */
static usart_receiver_t s_rx;

/** The response frame being built and transmitted. */
static uint8_t s_tx_buffer[BL_FRAME_HEADER_SIZE + BL_RESPONSE_MAX_PAYLOAD + BL_FRAME_CRC_SIZE];

/* Private functions ---------------------------------------------------------*/

/**
  * @brief  Makes the receiver wait for the start of a new frame.
  * @retval None
  */
static void usart_rx_restart(void)
{
  uint32_t primask = bl_lock();
  s_rx.count    = 0U;
  s_rx.expected = 0U;
  s_rx.ready    = 0U;
  bl_unlock(primask);
}

/**
  * @brief  Adds one received byte to the frame being assembled. Runs in the
  *         UART interrupt.
  * @param  byte  The received byte.
  * @retval None
  */
static void usart_rx_store(uint8_t byte)
{
  uint16_t count = s_rx.count;

  if (s_rx.ready != 0U)
  {
    /* The previous frame is still being processed: the link is half duplex,
       so nothing meaningful can arrive now (it may be our own echo) */
    return;
  }

  if (count == 0U)
  {
    /* Hunting for the first start byte */
    if (byte != BL_FRAME_SOF0_REQUEST)
    {
      return;
    }
  }
  else if (count == 1U)
  {
    /* The second start byte must follow immediately */
    if (byte != BL_FRAME_SOF1_REQUEST)
    {
      s_rx.count = (byte == BL_FRAME_SOF0_REQUEST) ? 1U : 0U;
      return;
    }
  }
  else
  {
    /* Header and payload bytes are stored as they come */
  }

  s_rx.buffer[count] = byte;
  count++;

  if (count == BL_FRAME_HEADER_SIZE)
  {
    /* The header is complete: the length field tells the size of the frame */
    uint16_t length = get_le16(&s_rx.buffer[BL_FRAME_OFFSET_LEN]);

    if (length > BL_FRAME_MAX_PAYLOAD)
    {
      /* Cannot be a frame for us: start hunting again */
      count = 0U;
    }
    else
    {
      s_rx.expected = (uint16_t)(BL_FRAME_HEADER_SIZE + length + BL_FRAME_CRC_SIZE);
    }
  }
  else if ((count > BL_FRAME_HEADER_SIZE) && (count == s_rx.expected))
  {
    /* Last byte of the frame: hand it over to usart_process() */
    s_rx.ready = 1U;
  }
  else
  {
    /* Frame not complete yet */
  }

  s_rx.count = count;
}



/**
  * @brief  Completes the response frame in s_tx_buffer (header and CRC around
  *         the payload that is already in place) and transmits it.
  * @param  command       Command code of the request being answered.
  * @param  sequence      Sequence number of the request being answered.
  * @param  payload_size  Size of the response payload (status byte + data).
  * @retval None
  */
static void usart_send_response(uint8_t command, uint8_t sequence, uint16_t payload_size)
{
  uint16_t crc_offset = (uint16_t)(BL_FRAME_HEADER_SIZE + payload_size);
  uint32_t crc;

  s_tx_buffer[0]                   = BL_FRAME_SOF0_RESPONSE;
  s_tx_buffer[1]                   = BL_FRAME_SOF1_RESPONSE;
  s_tx_buffer[BL_FRAME_OFFSET_CMD] = command;
  s_tx_buffer[BL_FRAME_OFFSET_SEQ] = sequence;
  put_le16(&s_tx_buffer[BL_FRAME_OFFSET_LEN], payload_size);

  /* The CRC covers everything between the start bytes and the CRC itself */
  crc = crc32_calculate(&s_tx_buffer[BL_FRAME_OFFSET_CMD], (uint32_t)crc_offset - BL_FRAME_OFFSET_CMD);
  put_le32(&s_tx_buffer[crc_offset], crc);

  bl_send(s_tx_buffer, (uint16_t)(crc_offset + BL_FRAME_CRC_SIZE));
}

/**
  * @brief  Checks the complete frame in the receive buffer, executes its
  *         command and sends the response.
  * @retval None
  */
static void usart_handle_frame(void)
{
  uint8_t    *frame        = s_rx.buffer;
  uint8_t     command      = frame[BL_FRAME_OFFSET_CMD];
  uint8_t     sequence     = frame[BL_FRAME_OFFSET_SEQ];
  uint16_t    length       = get_le16(&frame[BL_FRAME_OFFSET_LEN]);
  uint8_t    *payload      = &frame[BL_FRAME_HEADER_SIZE];
  uint8_t    *response     = &s_tx_buffer[BL_FRAME_HEADER_SIZE];   /* response[0] is the status */
  uint16_t    response_size = 1U;
  bool        run_application = false;
  bl_status_t status;

  /* A damaged frame is dropped silently: the PC software repeats the request
     when no response arrives */
  if (crc32_calculate(&frame[BL_FRAME_OFFSET_CMD], (uint32_t)(BL_FRAME_HEADER_SIZE - BL_FRAME_OFFSET_CMD) + length)
      != get_le32(&payload[length]))
  {
    return;
  }

  /* The PC software is talking to us: stay in the bootloader */
#if !BL_TEST_LEGACY
  /* HELLO is read-only. It never resets an index, refreshes the idle timer
     or invalidates a legitimate retry. Only a new boot can reset the index. */
  uint8_t aad[19] = {'Q', '3', sequence};
  uint8_t challenge[20];
  if (!bl_epoch || command != 0x7EU || (length != 32U && length < BL_REQ_EXTRA)) return;
  memcpy(aad + 3, payload, 16);
  if (!bl_open(link_key, aad, 3, payload + 16, length - 16, payload)) return;
  aad[0] = 'R';
  bl_uid(challenge);
  put_le32(challenge + 12, bl_epoch);
  put_le32(challenge + 16, next_request);
  if (length == 32U) {
    memcpy(response + 16, challenge, sizeof(challenge));
    bl_seal(link_key, aad, sizeof(aad), response + 16, sizeof(challenge), response);
    usart_send_response(command, sequence, 16 + sizeof(challenge));
    return;
  }
  if (last_size && !memcmp(last_tag, payload, 16)) {
    /* Exactly the last authenticated request: reply without dispatching it. */
    memcpy(response, last_reply, last_size);
    usart_send_response(command, sequence, last_size);
    return;
  }
  if (next_request == UINT32_MAX || memcmp(payload + 32, challenge, sizeof(challenge))) return;
  ++next_request; /* consume even when the inner command returns an error */
  command = payload[52];
  payload += BL_REQ_EXTRA;
  length -= BL_REQ_EXTRA;
  response += BL_RSP_EXTRA;
#endif
  software_update_activity();

  switch (command)
  {
    case BL_CMD_GET_INFO:
      if (length != 0U)
      {
        status = BL_STATUS_BAD_LENGTH;
      }
      else
      {
        response_size += software_update_get_info(&response[1]);
        status = BL_STATUS_OK;
      }
      break;

    case BL_CMD_START:
      status = software_update_start(payload, length);
      break;

    case BL_CMD_DATA:
    {
      uint16_t next_index = 0U;

      status = software_update_data(payload, length, &next_index);
      put_le16(&response[1], next_index);
      response_size += 2U;
      break;
    }

    case BL_CMD_END:
    {
      uint32_t image_crc = 0U;

      status = (length != 0U) ? BL_STATUS_BAD_LENGTH : software_update_finish(&image_crc);
      put_le32(&response[1], image_crc);
      response_size += 4U;
      break;
    }

    case BL_CMD_RUN_APP:
      if (length != 0U)
      {
        status = BL_STATUS_BAD_LENGTH;
      }
      else if (!software_update_app_is_valid())
      {
        status = BL_STATUS_NO_APPLICATION;
      }
      else
      {
        status = BL_STATUS_OK;
        run_application = true;
      }
      break;

    default:
      status = BL_STATUS_BAD_COMMAND;
      break;
  }

  response[0] = (uint8_t)status;
#if !BL_TEST_LEGACY
  /* Authenticate the reply against this exact request, including its random salt. */
  bl_seal(link_key, aad, sizeof(aad), response, response_size, response - 16);
  response_size += BL_RSP_EXTRA;
  memcpy(last_tag, aad + 3, sizeof(last_tag));
  memcpy(last_reply, response - 16, response_size);
  last_size = response_size;
  command = 0x7EU;
#endif
  usart_send_response(command, sequence, response_size);

  /* The response has completely left the UART: now the bootloader can go */
  if (run_application)
  {
    software_update_run_application();
  }
}

/* Exported functions --------------------------------------------------------*/

void usart_functions_init(void)
{
  usart_rx_restart();
  bl_listen();
}

void bl_receive_byte(uint8_t byte)
{
  uint32_t now = bl_millis();
  if (s_rx.ready == 0 && now - s_rx.last_byte_tick >= BL_FRAME_TIMEOUT_MS)
    s_rx.count = 0;
  usart_rx_store(byte);
  s_rx.last_byte_tick = now;
}

void bl_receive_error(void)
{
  if (s_rx.ready == 0) s_rx.count = 0;
}

void usart_process(void)
{
  if (s_rx.ready != 0U)
  {
    usart_handle_frame();
    usart_rx_restart();
  }
  else if ((s_rx.count != 0U) && ((bl_millis() - s_rx.last_byte_tick) >= BL_FRAME_TIMEOUT_MS))
  {
    /* The sender stopped in the middle of a frame: forget the beginning, so
       the next frame is recognised from its first byte. The check is repeated
       with the interrupt masked because a byte may have arrived meanwhile. */
    uint32_t primask = bl_lock();
    if ((s_rx.ready == 0U) && ((bl_millis() - s_rx.last_byte_tick) >= BL_FRAME_TIMEOUT_MS))
    {
      s_rx.count = 0U;
    }
    bl_unlock(primask);
  }
  else
  {
    /* Nothing to do */
  }
}
