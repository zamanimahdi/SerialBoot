/**
  ******************************************************************************
  * @file    aes_ccm.h
  * @brief   AES-CCM authenticated encryption (NIST SP 800-38C / RFC 3610).
  *
  *          CCM (Counter with CBC-MAC) encrypts a message and at the same time
  *          computes an authentication tag over it. The receiver decrypts the
  *          message and only accepts it when the tag matches, which proves
  *          that the sender owns the key and that not a single bit was
  *          changed on the way. CCM only uses the encryption direction of
  *          AES, which keeps the code small.
  *
  *          This implementation uses the 13-byte nonce of IEEE 802.15.4 /
  *          Bluetooth LE (a 2-byte length field, so one message can be up to
  *          65535 bytes long). It interoperates with every standard CCM
  *          implementation, for example AESCCM of the Python "cryptography"
  *          package or EVP_aes_128_ccm of OpenSSL.
  *
  *          Rules for a safe use of CCM:
  *            - never encrypt two different messages with the same key and
  *              the same nonce;
  *            - never use data that failed aes_ccm_decrypt() (the function
  *              wipes it for that reason).
  ******************************************************************************
  */

#ifndef AES_CCM_H
#define AES_CCM_H

#ifdef __cplusplus
extern "C" {
#endif

#include <stdbool.h>
#include <stdint.h>

#include "aes.h"

/** Size of the nonce in bytes. */
#define AES_CCM_NONCE_SIZE      13U

/** Smallest / largest size of the authentication tag in bytes (must be even). */
#define AES_CCM_TAG_SIZE_MIN    4U
#define AES_CCM_TAG_SIZE_MAX    16U

/** Largest size of the additional authenticated data in bytes. */
#define AES_CCM_AAD_SIZE_MAX    0xFEFFU

/**
  * @brief  Encrypts a message in place and computes its authentication tag.
  * @param  ctx       AES context initialised by aes_init().
  * @param  nonce     AES_CCM_NONCE_SIZE bytes, unique for every message
  *                   encrypted with the same key.
  * @param  aad       Additional data that is authenticated but not encrypted
  *                   (may be NULL when @p aad_size is 0).
  * @param  aad_size  Size of the additional data, 0..AES_CCM_AAD_SIZE_MAX.
  * @param  data      Plaintext on entry, ciphertext on return (may be NULL
  *                   when @p size is 0).
  * @param  size      Size of the message in bytes.
  * @param  tag       Receives the authentication tag.
  * @param  tag_size  Size of the tag: 4, 6, 8, 10, 12, 14 or 16 bytes.
  * @retval true   Success.
  * @retval false  Invalid parameter; nothing was modified.
  */
bool aes_ccm_encrypt(const aes_ctx_t *ctx, const uint8_t nonce[AES_CCM_NONCE_SIZE],
                     const uint8_t *aad, uint16_t aad_size,
                     uint8_t *data, uint16_t size,
                     uint8_t *tag, uint8_t tag_size);

/**
  * @brief  Decrypts a message in place and verifies its authentication tag.
  * @param  ctx       AES context initialised by aes_init().
  * @param  nonce     The nonce that was used for the encryption.
  * @param  aad       The additional authenticated data of the message (may be
  *                   NULL when @p aad_size is 0).
  * @param  aad_size  Size of the additional data, 0..AES_CCM_AAD_SIZE_MAX.
  * @param  data      Ciphertext on entry, plaintext on return.
  * @param  size      Size of the message in bytes.
  * @param  tag       The authentication tag received with the message.
  * @param  tag_size  Size of the tag: 4, 6, 8, 10, 12, 14 or 16 bytes.
  * @retval true   The message is authentic; @p data holds the plaintext.
  * @retval false  Wrong key, damaged or forged message, or invalid parameter.
  *                The content of @p data has been erased.
  */
bool aes_ccm_decrypt(const aes_ctx_t *ctx, const uint8_t nonce[AES_CCM_NONCE_SIZE],
                     const uint8_t *aad, uint16_t aad_size,
                     uint8_t *data, uint16_t size,
                     const uint8_t *tag, uint8_t tag_size);

#ifdef __cplusplus
}
#endif

#endif /* AES_CCM_H */
