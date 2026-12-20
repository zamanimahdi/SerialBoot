/**
  ******************************************************************************
  * @file    aes_ccm.c
  * @brief   AES-CCM authenticated encryption (NIST SP 800-38C / RFC 3610).
  *
  *          CCM combines two uses of the AES block cipher:
  *
  *          1. CBC-MAC for authentication. The blocks
  *               B0 = flags | nonce | message length
  *               [length of the additional data | additional data | padding]
  *               message | padding
  *             are chained through AES: X = AES(X ^ Bi). The final X is the
  *             MAC of the whole message.
  *
  *          2. Counter mode for encryption. The counter blocks
  *               Ai = flags | nonce | counter i
  *             are encrypted to the key stream Si = AES(Ai). S1, S2, ... are
  *             XORed over the message; S0 is XORed over the MAC, which gives
  *             the transmitted tag.
  *
  *          With the 13-byte nonce used here the counter and the message
  *          length are both 2 bytes long (L = 2 in the notation of RFC 3610).
  ******************************************************************************
  */

#include "aes_ccm.h"

#include <string.h>

/* Private constants ---------------------------------------------------------*/

/** Size of the length / counter field in bytes (15 - nonce size). */
#define CCM_L                   (15U - AES_CCM_NONCE_SIZE)

/** Flag of block B0: additional authenticated data is present. */
#define CCM_FLAG_ADATA          0x40U

/* Private functions ---------------------------------------------------------*/

/**
  * @brief  Runs both halves of CCM over a message.
  * @param  ctx       AES context.
  * @param  nonce     Nonce of the message.
  * @param  aad       Additional authenticated data (not NULL if aad_size > 0).
  * @param  aad_size  Size of the additional data.
  * @param  data      Message, processed in place.
  * @param  size      Size of the message.
  * @param  tag_size  Size of the tag (already validated).
  * @param  decrypt   false: data is plaintext and gets encrypted,
  *                   true:  data is ciphertext and gets decrypted.
  * @param  tag       Receives the tag_size bytes of the tag of the message.
  * @retval None
  */
static void ccm_process(const aes_ctx_t *ctx, const uint8_t nonce[AES_CCM_NONCE_SIZE],
                        const uint8_t *aad, uint16_t aad_size,
                        uint8_t *data, uint16_t size,
                        uint8_t tag_size, bool decrypt, uint8_t *tag)
{
  uint8_t  mac[AES_BLOCK_SIZE];      /* running CBC-MAC value X          */
  uint8_t  counter[AES_BLOCK_SIZE];  /* counter block Ai                 */
  uint8_t  stream[AES_BLOCK_SIZE];   /* key stream block Si = AES(Ai)    */
  uint16_t offset;
  uint8_t  i;

  /* --- CBC-MAC: block B0 = flags | nonce | message length -------------------*/
  mac[0] = (uint8_t)((((tag_size - 2U) / 2U) << 3) | (CCM_L - 1U));
  if (aad_size != 0U)
  {
    mac[0] |= CCM_FLAG_ADATA;
  }
  memcpy(&mac[1], nonce, AES_CCM_NONCE_SIZE);
  mac[14] = (uint8_t)(size >> 8);
  mac[15] = (uint8_t)size;
  aes_encrypt_block(ctx, mac, mac);

  /* --- CBC-MAC: additional data, prefixed with its 2-byte length ------------*/
  if (aad_size != 0U)
  {
    mac[0] ^= (uint8_t)(aad_size >> 8);
    mac[1] ^= (uint8_t)aad_size;
    i = 2U;

    for (offset = 0U; offset < aad_size; offset++)
    {
      mac[i] ^= aad[offset];
      i++;
      if (i == AES_BLOCK_SIZE)
      {
        aes_encrypt_block(ctx, mac, mac);
        i = 0U;
      }
    }

    /* The last, partial block is zero padded: XOR with zero changes nothing */
    if (i != 0U)
    {
      aes_encrypt_block(ctx, mac, mac);
    }
  }

  /* --- Counter block A0 = flags | nonce | 0 ---------------------------------*/
  counter[0] = (uint8_t)(CCM_L - 1U);
  memcpy(&counter[1], nonce, AES_CCM_NONCE_SIZE);
  counter[14] = 0U;
  counter[15] = 0U;

  /* --- Message: counter mode and CBC-MAC, one block at a time ---------------*/
  for (offset = 0U; offset < size; offset += AES_BLOCK_SIZE)
  {
    uint16_t remaining = (uint16_t)(size - offset);
    uint8_t  count     = (remaining < AES_BLOCK_SIZE) ? (uint8_t)remaining : (uint8_t)AES_BLOCK_SIZE;
    uint8_t *block     = &data[offset];

    /* Next counter value (big endian); the message blocks start at A1 */
    counter[15]++;
    if (counter[15] == 0U)
    {
      counter[14]++;
    }
    aes_encrypt_block(ctx, counter, stream);

    /* The MAC is always computed over the plaintext */
    for (i = 0U; i < count; i++)
    {
      if (decrypt)
      {
        block[i] ^= stream[i];
        mac[i]   ^= block[i];
      }
      else
      {
        mac[i]   ^= block[i];
        block[i] ^= stream[i];
      }
    }
    aes_encrypt_block(ctx, mac, mac);
  }

  /* --- Tag = first bytes of the MAC, encrypted with key stream block S0 -----*/
  counter[14] = 0U;
  counter[15] = 0U;
  aes_encrypt_block(ctx, counter, stream);

  for (i = 0U; i < tag_size; i++)
  {
    tag[i] = (uint8_t)(mac[i] ^ stream[i]);
  }
}

/**
  * @brief  Checks the parameters shared by aes_ccm_encrypt() / aes_ccm_decrypt().
  * @retval true if the parameters are valid.
  */
static bool ccm_parameters_valid(const uint8_t *aad, uint16_t aad_size,
                                 const uint8_t *data, uint16_t size, uint8_t tag_size)
{
  if ((tag_size < AES_CCM_TAG_SIZE_MIN) || (tag_size > AES_CCM_TAG_SIZE_MAX) || ((tag_size & 1U) != 0U))
  {
    return false;
  }
  if ((aad_size > AES_CCM_AAD_SIZE_MAX) || ((aad_size != 0U) && (aad == NULL)))
  {
    return false;
  }
  if ((size != 0U) && (data == NULL))
  {
    return false;
  }
  return true;
}

/* Exported functions --------------------------------------------------------*/

bool aes_ccm_encrypt(const aes_ctx_t *ctx, const uint8_t nonce[AES_CCM_NONCE_SIZE],
                     const uint8_t *aad, uint16_t aad_size,
                     uint8_t *data, uint16_t size,
                     uint8_t *tag, uint8_t tag_size)
{
  if (!ccm_parameters_valid(aad, aad_size, data, size, tag_size))
  {
    return false;
  }

  ccm_process(ctx, nonce, aad, aad_size, data, size, tag_size, false, tag);
  return true;
}

bool aes_ccm_decrypt(const aes_ctx_t *ctx, const uint8_t nonce[AES_CCM_NONCE_SIZE],
                     const uint8_t *aad, uint16_t aad_size,
                     uint8_t *data, uint16_t size,
                     const uint8_t *tag, uint8_t tag_size)
{
  uint8_t computed[AES_CCM_TAG_SIZE_MAX];
  uint8_t difference = 0U;
  uint8_t i;

  if (!ccm_parameters_valid(aad, aad_size, data, size, tag_size))
  {
    return false;
  }

  ccm_process(ctx, nonce, aad, aad_size, data, size, tag_size, true, computed);

  /* Compare every byte, without an early exit, so the time taken does not
     reveal how many leading bytes of a forged tag were correct */
  for (i = 0U; i < tag_size; i++)
  {
    difference |= (uint8_t)(computed[i] ^ tag[i]);
  }

  if (difference != 0U)
  {
    /* Never hand unauthenticated plaintext to the caller */
    if (size != 0U)
    {
      memset(data, 0, size);
    }
    return false;
  }

  return true;
}
