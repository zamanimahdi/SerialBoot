/**
  ******************************************************************************
  * @file    aes.h
  * @brief   AES block cipher (FIPS-197) for AES-128, AES-192 and AES-256.
  *
  *          Small, table based, byte oriented implementation for 8/16/32-bit
  *          microcontrollers. It is plain ISO C without any dependency on the
  *          hardware, the compiler or the rest of the project, so the two
  *          files aes.c / aes.h can be dropped into any project.
  *
  *          The library provides the bare block cipher (one 16-byte block at
  *          a time). Modes of operation are built on top of it, see aes_ccm.h
  *          for the authenticated CCM mode used by the bootloader.
  *
  *          Usage:
  * @code
  *            aes_ctx_t ctx;
  *            uint8_t   block[AES_BLOCK_SIZE];
  *
  *            aes_init(&ctx, key, 128);              // expand the key once
  *            aes_encrypt_block(&ctx, block, block); // in place is allowed
  *            aes_decrypt_block(&ctx, block, block);
  * @endcode
  ******************************************************************************
  */

#ifndef AES_H
#define AES_H

#ifdef __cplusplus
extern "C" {
#endif

#include <stdbool.h>
#include <stdint.h>

/** Size of one AES block in bytes (the same for every key length). */
#define AES_BLOCK_SIZE          16U

/** Number of rounds of the longest key (AES-256). */
#define AES_MAX_ROUNDS          14U

/** Size of the expanded key of AES-256 in bytes: one round key per round + 1. */
#define AES_ROUND_KEYS_SIZE     (AES_BLOCK_SIZE * (AES_MAX_ROUNDS + 1U))

/**
  * Set to 0 to leave aes_decrypt_block() and its 256-byte table out of the
  * build. Counter based modes such as CCM only ever use the encryption
  * direction. (With GCC the unused function is removed by the linker anyway.)
  */
#ifndef AES_ENABLE_DECRYPT
#define AES_ENABLE_DECRYPT      1
#endif

/**
  * @brief AES context: the expanded key. Created by aes_init().
  */
typedef struct
{
  uint8_t round_keys[AES_ROUND_KEYS_SIZE];  /*!< Round keys, 16 bytes per round       */
  uint8_t rounds;                           /*!< Number of rounds: 10, 12 or 14       */
} aes_ctx_t;

/**
  * @brief  Expands a cipher key into the round keys of the context.
  * @param  ctx       Context to initialise.
  * @param  key       Cipher key, key_bits / 8 bytes long.
  * @param  key_bits  Key length in bits: 128, 192 or 256.
  * @retval true   The context is ready.
  * @retval false  The key length is not supported; the context is unchanged.
  */
bool aes_init(aes_ctx_t *ctx, const uint8_t *key, uint16_t key_bits);

/**
  * @brief  Encrypts one 16-byte block (the AES "Cipher" function).
  * @param  ctx  Context initialised by aes_init().
  * @param  in   Plaintext block.
  * @param  out  Ciphertext block. May be the same buffer as @p in.
  * @retval None
  */
void aes_encrypt_block(const aes_ctx_t *ctx, const uint8_t in[AES_BLOCK_SIZE], uint8_t out[AES_BLOCK_SIZE]);

#if AES_ENABLE_DECRYPT
/**
  * @brief  Decrypts one 16-byte block (the AES "InvCipher" function).
  * @param  ctx  Context initialised by aes_init().
  * @param  in   Ciphertext block.
  * @param  out  Plaintext block. May be the same buffer as @p in.
  * @retval None
  */
void aes_decrypt_block(const aes_ctx_t *ctx, const uint8_t in[AES_BLOCK_SIZE], uint8_t out[AES_BLOCK_SIZE]);
#endif /* AES_ENABLE_DECRYPT */

#ifdef __cplusplus
}
#endif

#endif /* AES_H */
