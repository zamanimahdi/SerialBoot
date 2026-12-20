/**
  ******************************************************************************
  * @file    aes.c
  * @brief   AES block cipher (FIPS-197) for AES-128, AES-192 and AES-256.
  *
  *          The 16-byte state is stored column by column, exactly as the bytes
  *          appear in the input block:
  *
  *                 column 0  column 1  column 2  column 3
  *          row 0    s[0]      s[4]      s[8]      s[12]
  *          row 1    s[1]      s[5]      s[9]      s[13]
  *          row 2    s[2]      s[6]      s[10]     s[14]
  *          row 3    s[3]      s[7]      s[11]     s[15]
  *
  *          The S-box lookups are the only data dependent memory accesses. A
  *          Cortex-M0+ has no data cache, so they take the same time for every
  *          value and the implementation does not leak the key through timing.
  ******************************************************************************
  */

#include "aes.h"

#include <string.h>

/* Private constants ---------------------------------------------------------*/

/** Number of 32-bit words in one block / one round key (Nb in FIPS-197). */
#define AES_WORDS_PER_BLOCK   4U

/** Substitution table of SubBytes() and of the key expansion. */
static const uint8_t s_sbox[256] =
{
  0x63, 0x7C, 0x77, 0x7B, 0xF2, 0x6B, 0x6F, 0xC5, 0x30, 0x01, 0x67, 0x2B, 0xFE, 0xD7, 0xAB, 0x76,
  0xCA, 0x82, 0xC9, 0x7D, 0xFA, 0x59, 0x47, 0xF0, 0xAD, 0xD4, 0xA2, 0xAF, 0x9C, 0xA4, 0x72, 0xC0,
  0xB7, 0xFD, 0x93, 0x26, 0x36, 0x3F, 0xF7, 0xCC, 0x34, 0xA5, 0xE5, 0xF1, 0x71, 0xD8, 0x31, 0x15,
  0x04, 0xC7, 0x23, 0xC3, 0x18, 0x96, 0x05, 0x9A, 0x07, 0x12, 0x80, 0xE2, 0xEB, 0x27, 0xB2, 0x75,
  0x09, 0x83, 0x2C, 0x1A, 0x1B, 0x6E, 0x5A, 0xA0, 0x52, 0x3B, 0xD6, 0xB3, 0x29, 0xE3, 0x2F, 0x84,
  0x53, 0xD1, 0x00, 0xED, 0x20, 0xFC, 0xB1, 0x5B, 0x6A, 0xCB, 0xBE, 0x39, 0x4A, 0x4C, 0x58, 0xCF,
  0xD0, 0xEF, 0xAA, 0xFB, 0x43, 0x4D, 0x33, 0x85, 0x45, 0xF9, 0x02, 0x7F, 0x50, 0x3C, 0x9F, 0xA8,
  0x51, 0xA3, 0x40, 0x8F, 0x92, 0x9D, 0x38, 0xF5, 0xBC, 0xB6, 0xDA, 0x21, 0x10, 0xFF, 0xF3, 0xD2,
  0xCD, 0x0C, 0x13, 0xEC, 0x5F, 0x97, 0x44, 0x17, 0xC4, 0xA7, 0x7E, 0x3D, 0x64, 0x5D, 0x19, 0x73,
  0x60, 0x81, 0x4F, 0xDC, 0x22, 0x2A, 0x90, 0x88, 0x46, 0xEE, 0xB8, 0x14, 0xDE, 0x5E, 0x0B, 0xDB,
  0xE0, 0x32, 0x3A, 0x0A, 0x49, 0x06, 0x24, 0x5C, 0xC2, 0xD3, 0xAC, 0x62, 0x91, 0x95, 0xE4, 0x79,
  0xE7, 0xC8, 0x37, 0x6D, 0x8D, 0xD5, 0x4E, 0xA9, 0x6C, 0x56, 0xF4, 0xEA, 0x65, 0x7A, 0xAE, 0x08,
  0xBA, 0x78, 0x25, 0x2E, 0x1C, 0xA6, 0xB4, 0xC6, 0xE8, 0xDD, 0x74, 0x1F, 0x4B, 0xBD, 0x8B, 0x8A,
  0x70, 0x3E, 0xB5, 0x66, 0x48, 0x03, 0xF6, 0x0E, 0x61, 0x35, 0x57, 0xB9, 0x86, 0xC1, 0x1D, 0x9E,
  0xE1, 0xF8, 0x98, 0x11, 0x69, 0xD9, 0x8E, 0x94, 0x9B, 0x1E, 0x87, 0xE9, 0xCE, 0x55, 0x28, 0xDF,
  0x8C, 0xA1, 0x89, 0x0D, 0xBF, 0xE6, 0x42, 0x68, 0x41, 0x99, 0x2D, 0x0F, 0xB0, 0x54, 0xBB, 0x16
};

#if AES_ENABLE_DECRYPT
/** Inverse substitution table of InvSubBytes(). */
static const uint8_t s_inv_sbox[256] =
{
  0x52, 0x09, 0x6A, 0xD5, 0x30, 0x36, 0xA5, 0x38, 0xBF, 0x40, 0xA3, 0x9E, 0x81, 0xF3, 0xD7, 0xFB,
  0x7C, 0xE3, 0x39, 0x82, 0x9B, 0x2F, 0xFF, 0x87, 0x34, 0x8E, 0x43, 0x44, 0xC4, 0xDE, 0xE9, 0xCB,
  0x54, 0x7B, 0x94, 0x32, 0xA6, 0xC2, 0x23, 0x3D, 0xEE, 0x4C, 0x95, 0x0B, 0x42, 0xFA, 0xC3, 0x4E,
  0x08, 0x2E, 0xA1, 0x66, 0x28, 0xD9, 0x24, 0xB2, 0x76, 0x5B, 0xA2, 0x49, 0x6D, 0x8B, 0xD1, 0x25,
  0x72, 0xF8, 0xF6, 0x64, 0x86, 0x68, 0x98, 0x16, 0xD4, 0xA4, 0x5C, 0xCC, 0x5D, 0x65, 0xB6, 0x92,
  0x6C, 0x70, 0x48, 0x50, 0xFD, 0xED, 0xB9, 0xDA, 0x5E, 0x15, 0x46, 0x57, 0xA7, 0x8D, 0x9D, 0x84,
  0x90, 0xD8, 0xAB, 0x00, 0x8C, 0xBC, 0xD3, 0x0A, 0xF7, 0xE4, 0x58, 0x05, 0xB8, 0xB3, 0x45, 0x06,
  0xD0, 0x2C, 0x1E, 0x8F, 0xCA, 0x3F, 0x0F, 0x02, 0xC1, 0xAF, 0xBD, 0x03, 0x01, 0x13, 0x8A, 0x6B,
  0x3A, 0x91, 0x11, 0x41, 0x4F, 0x67, 0xDC, 0xEA, 0x97, 0xF2, 0xCF, 0xCE, 0xF0, 0xB4, 0xE6, 0x73,
  0x96, 0xAC, 0x74, 0x22, 0xE7, 0xAD, 0x35, 0x85, 0xE2, 0xF9, 0x37, 0xE8, 0x1C, 0x75, 0xDF, 0x6E,
  0x47, 0xF1, 0x1A, 0x71, 0x1D, 0x29, 0xC5, 0x89, 0x6F, 0xB7, 0x62, 0x0E, 0xAA, 0x18, 0xBE, 0x1B,
  0xFC, 0x56, 0x3E, 0x4B, 0xC6, 0xD2, 0x79, 0x20, 0x9A, 0xDB, 0xC0, 0xFE, 0x78, 0xCD, 0x5A, 0xF4,
  0x1F, 0xDD, 0xA8, 0x33, 0x88, 0x07, 0xC7, 0x31, 0xB1, 0x12, 0x10, 0x59, 0x27, 0x80, 0xEC, 0x5F,
  0x60, 0x51, 0x7F, 0xA9, 0x19, 0xB5, 0x4A, 0x0D, 0x2D, 0xE5, 0x7A, 0x9F, 0x93, 0xC9, 0x9C, 0xEF,
  0xA0, 0xE0, 0x3B, 0x4D, 0xAE, 0x2A, 0xF5, 0xB0, 0xC8, 0xEB, 0xBB, 0x3C, 0x83, 0x53, 0x99, 0x61,
  0x17, 0x2B, 0x04, 0x7E, 0xBA, 0x77, 0xD6, 0x26, 0xE1, 0x69, 0x14, 0x63, 0x55, 0x21, 0x0C, 0x7D
};
#endif /* AES_ENABLE_DECRYPT */

/* Private functions ---------------------------------------------------------*/

/**
  * @brief  Multiplies a byte by x (i.e. by 2) in the finite field GF(2^8) of
  *         AES, reducing by the polynomial x^8 + x^4 + x^3 + x + 1 (0x11B).
  * @param  value  Field element.
  * @retval value * 2 in GF(2^8).
  */
static uint8_t aes_xtime(uint8_t value)
{
  return (uint8_t)((uint8_t)(value << 1) ^ (((value & 0x80U) != 0U) ? 0x1BU : 0x00U));
}

/**
  * @brief  AddRoundKey(): XORs one 16-byte round key into the state.
  * @param  state      State to modify.
  * @param  round_key  Round key to add.
  * @retval None
  */
static void aes_add_round_key(uint8_t state[AES_BLOCK_SIZE], const uint8_t *round_key)
{
  uint8_t i;

  for (i = 0U; i < AES_BLOCK_SIZE; i++)
  {
    state[i] ^= round_key[i];
  }
}

/**
  * @brief  SubBytes() and ShiftRows() in one pass: every byte is replaced
  *         through the S-box and row r is rotated left by r columns.
  * @param  s  State to modify.
  * @retval None
  */
static void aes_sub_bytes_shift_rows(uint8_t s[AES_BLOCK_SIZE])
{
  uint8_t tmp;

  /* Row 0: not shifted */
  s[0]  = s_sbox[s[0]];
  s[4]  = s_sbox[s[4]];
  s[8]  = s_sbox[s[8]];
  s[12] = s_sbox[s[12]];

  /* Row 1: rotated left by one column */
  tmp   = s_sbox[s[1]];
  s[1]  = s_sbox[s[5]];
  s[5]  = s_sbox[s[9]];
  s[9]  = s_sbox[s[13]];
  s[13] = tmp;

  /* Row 2: rotated left by two columns (two swaps) */
  tmp   = s_sbox[s[2]];
  s[2]  = s_sbox[s[10]];
  s[10] = tmp;
  tmp   = s_sbox[s[6]];
  s[6]  = s_sbox[s[14]];
  s[14] = tmp;

  /* Row 3: rotated left by three columns (= right by one) */
  tmp   = s_sbox[s[15]];
  s[15] = s_sbox[s[11]];
  s[11] = s_sbox[s[7]];
  s[7]  = s_sbox[s[3]];
  s[3]  = tmp;
}

/**
  * @brief  MixColumns(): multiplies every column of the state by the fixed
  *         matrix {02 03 01 01 / 01 02 03 01 / 01 01 02 03 / 03 01 01 02}.
  *
  *         With t = a0 ^ a1 ^ a2 ^ a3 the first row 2*a0 ^ 3*a1 ^ a2 ^ a3
  *         equals a0 ^ t ^ 2*(a0 ^ a1), and likewise for the other rows, so
  *         one xtime() per byte is enough.
  * @param  s  State to modify.
  * @retval None
  */
static void aes_mix_columns(uint8_t s[AES_BLOCK_SIZE])
{
  uint8_t column;

  for (column = 0U; column < AES_WORDS_PER_BLOCK; column++)
  {
    uint8_t *a   = &s[4U * column];
    uint8_t  a0  = a[0];
    uint8_t  all = (uint8_t)(a[0] ^ a[1] ^ a[2] ^ a[3]);

    a[0] ^= (uint8_t)(all ^ aes_xtime((uint8_t)(a[0] ^ a[1])));
    a[1] ^= (uint8_t)(all ^ aes_xtime((uint8_t)(a[1] ^ a[2])));
    a[2] ^= (uint8_t)(all ^ aes_xtime((uint8_t)(a[2] ^ a[3])));
    a[3] ^= (uint8_t)(all ^ aes_xtime((uint8_t)(a[3] ^ a0)));
  }
}

#if AES_ENABLE_DECRYPT
/**
  * @brief  InvShiftRows() and InvSubBytes() in one pass: row r is rotated
  *         right by r columns and every byte is replaced through the inverse
  *         S-box.
  * @param  s  State to modify.
  * @retval None
  */
static void aes_inv_shift_rows_sub_bytes(uint8_t s[AES_BLOCK_SIZE])
{
  uint8_t tmp;

  /* Row 0: not shifted */
  s[0]  = s_inv_sbox[s[0]];
  s[4]  = s_inv_sbox[s[4]];
  s[8]  = s_inv_sbox[s[8]];
  s[12] = s_inv_sbox[s[12]];

  /* Row 1: rotated right by one column */
  tmp   = s_inv_sbox[s[13]];
  s[13] = s_inv_sbox[s[9]];
  s[9]  = s_inv_sbox[s[5]];
  s[5]  = s_inv_sbox[s[1]];
  s[1]  = tmp;

  /* Row 2: rotated right by two columns (two swaps) */
  tmp   = s_inv_sbox[s[2]];
  s[2]  = s_inv_sbox[s[10]];
  s[10] = tmp;
  tmp   = s_inv_sbox[s[6]];
  s[6]  = s_inv_sbox[s[14]];
  s[14] = tmp;

  /* Row 3: rotated right by three columns (= left by one) */
  tmp   = s_inv_sbox[s[3]];
  s[3]  = s_inv_sbox[s[7]];
  s[7]  = s_inv_sbox[s[11]];
  s[11] = s_inv_sbox[s[15]];
  s[15] = tmp;
}

/**
  * @brief  InvMixColumns(): multiplies every column of the state by the
  *         inverse matrix {0E 0B 0D 09 / 09 0E 0B 0D / 0D 09 0E 0B / 0B 0D 09 0E}.
  *
  *         The inverse matrix is the product of the MixColumns() matrix and
  *         {05 00 04 00 / 00 05 00 04 / 04 00 05 00 / 00 04 00 05}. The columns
  *         are therefore first multiplied by this simple matrix (two xtime()
  *         per pair of bytes) and then passed through aes_mix_columns().
  * @param  s  State to modify.
  * @retval None
  */
static void aes_inv_mix_columns(uint8_t s[AES_BLOCK_SIZE])
{
  uint8_t column;

  for (column = 0U; column < AES_WORDS_PER_BLOCK; column++)
  {
    uint8_t *a = &s[4U * column];
    uint8_t  u = aes_xtime(aes_xtime((uint8_t)(a[0] ^ a[2])));   /* 4 * (a0 ^ a2) */
    uint8_t  v = aes_xtime(aes_xtime((uint8_t)(a[1] ^ a[3])));   /* 4 * (a1 ^ a3) */

    a[0] ^= u;
    a[1] ^= v;
    a[2] ^= u;
    a[3] ^= v;
  }

  aes_mix_columns(s);
}
#endif /* AES_ENABLE_DECRYPT */

/* Exported functions --------------------------------------------------------*/

bool aes_init(aes_ctx_t *ctx, const uint8_t *key, uint16_t key_bits)
{
  uint8_t  *w = ctx->round_keys;  /* expanded key, addressed byte by byte           */
  uint8_t   key_words;            /* key length in 32-bit words (Nk in FIPS-197)    */
  uint8_t   position = 0U;        /* index of the current word modulo key_words     */
  uint8_t   rcon = 0x01U;         /* round constant: successive powers of x         */
  uint16_t  key_bytes;
  uint16_t  total_bytes;
  uint16_t  i;

  switch (key_bits)
  {
    case 128U:
      key_words = 4U;
      break;
    case 192U:
      key_words = 6U;
      break;
    case 256U:
      key_words = 8U;
      break;
    default:
      return false;
  }

  ctx->rounds = (uint8_t)(key_words + 6U);
  key_bytes   = (uint16_t)(4U * key_words);
  total_bytes = (uint16_t)(AES_BLOCK_SIZE * (ctx->rounds + 1U));

  /* The first round key(s) are the cipher key itself */
  memcpy(w, key, key_bytes);

  /* Every following word is the XOR of the previous word (transformed at the
     start of each key-sized group) and the word one key length earlier */
  for (i = key_bytes; i < total_bytes; i += 4U)
  {
    uint8_t temp[4];
    uint8_t k;

    memcpy(temp, &w[i - 4U], 4U);

    if (position == 0U)
    {
      /* RotWord(), SubWord() and the round constant */
      uint8_t first = temp[0];

      temp[0] = (uint8_t)(s_sbox[temp[1]] ^ rcon);
      temp[1] = s_sbox[temp[2]];
      temp[2] = s_sbox[temp[3]];
      temp[3] = s_sbox[first];
      rcon    = aes_xtime(rcon);
    }
    else if ((key_words > 6U) && (position == 4U))
    {
      /* AES-256 only: an extra SubWord() in the middle of each group */
      for (k = 0U; k < 4U; k++)
      {
        temp[k] = s_sbox[temp[k]];
      }
    }
    else
    {
      /* Plain XOR for every other word */
    }

    for (k = 0U; k < 4U; k++)
    {
      w[i + k] = (uint8_t)(w[i - key_bytes + k] ^ temp[k]);
    }

    position++;
    if (position == key_words)
    {
      position = 0U;
    }
  }

  return true;
}

void aes_encrypt_block(const aes_ctx_t *ctx, const uint8_t in[AES_BLOCK_SIZE], uint8_t out[AES_BLOCK_SIZE])
{
  const uint8_t *round_key = ctx->round_keys;
  uint8_t        state[AES_BLOCK_SIZE];
  uint8_t        round;

  memcpy(state, in, AES_BLOCK_SIZE);
  aes_add_round_key(state, round_key);

  /* rounds - 1 full rounds, then a final round without MixColumns() */
  for (round = 1U; round < ctx->rounds; round++)
  {
    round_key += AES_BLOCK_SIZE;
    aes_sub_bytes_shift_rows(state);
    aes_mix_columns(state);
    aes_add_round_key(state, round_key);
  }

  round_key += AES_BLOCK_SIZE;
  aes_sub_bytes_shift_rows(state);
  aes_add_round_key(state, round_key);

  memcpy(out, state, AES_BLOCK_SIZE);
}

#if AES_ENABLE_DECRYPT
void aes_decrypt_block(const aes_ctx_t *ctx, const uint8_t in[AES_BLOCK_SIZE], uint8_t out[AES_BLOCK_SIZE])
{
  const uint8_t *round_key = &ctx->round_keys[AES_BLOCK_SIZE * ctx->rounds];
  uint8_t        state[AES_BLOCK_SIZE];
  uint8_t        round;

  /* The rounds of the cipher are undone in reverse order */
  memcpy(state, in, AES_BLOCK_SIZE);
  aes_add_round_key(state, round_key);

  for (round = 1U; round < ctx->rounds; round++)
  {
    round_key -= AES_BLOCK_SIZE;
    aes_inv_shift_rows_sub_bytes(state);
    aes_add_round_key(state, round_key);
    aes_inv_mix_columns(state);
  }

  round_key -= AES_BLOCK_SIZE;
  aes_inv_shift_rows_sub_bytes(state);
  aes_add_round_key(state, round_key);

  memcpy(out, state, AES_BLOCK_SIZE);
}
#endif /* AES_ENABLE_DECRYPT */
