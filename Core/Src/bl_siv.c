/** @file bl_siv.c AES-SIV, RFC 5297 sections 2.3 through 2.7. */
#include "bl_siv.h"
#include "aes.h"
#include <string.h>

/** Double a big-endian CMAC block in GF(2^128). */
static void dbl(uint8_t b[16])
{
    unsigned carry = b[0] >> 7;
    for (unsigned i = 0; i < 15; ++i)
        b[i] = (uint8_t)((b[i] << 1) | (b[i+1] >> 7));
    b[15] = (uint8_t)((b[15] << 1) ^ (0x87U & (0U - carry)));
}

/** XOR exactly one block into dst. */
static void mix(uint8_t *dst, const uint8_t *src)
{
    for (unsigned i = 0; i < 16; ++i) dst[i] ^= src[i];
}

/** AES-CMAC of p[0..n), including the empty message. */
static void cmac(const aes_ctx_t *ctx, const uint8_t *p, uint16_t n, uint8_t out[16])
{
    uint8_t k[16] = {0};
    aes_encrypt_block(ctx, k, k);
    dbl(k);
    memset(out, 0, 16);
    while (n > 16) {
        mix(out, p);
        aes_encrypt_block(ctx, out, out);
        p += 16;
        n -= 16;
    }
    if (n < 16) {
        dbl(k);
        out[n] ^= 0x80;
    }
    for (unsigned i = 0; i < n; ++i) out[i] ^= p[i];
    mix(out, k);
    aes_encrypt_block(ctx, out, out);
}

/** S2V with one associated string and one plaintext string. Restore the input. */
static void s2v(aes_ctx_t *ctx, const uint8_t *key, const uint8_t *aad, uint16_t an,
                uint8_t *p, uint16_t n, uint8_t *tag)
{
    uint8_t d[16], block[16] = {0};
    aes_init(ctx, key, 128);
    cmac(ctx, block, 16, d);
    dbl(d);
    cmac(ctx, aad, an, block);
    mix(d, block);
    if (n >= 16) {
        uint8_t *tail = p + (n - 16);
        mix(tail, d);
        cmac(ctx, p, n, tag);
        mix(tail, d);
    } else {
        dbl(d);
        d[n] ^= 0x80;
        for (unsigned i = 0; i < n; ++i) d[i] ^= p[i];
        cmac(ctx, d, 16, tag);
    }
}

/** CTR for messages up to 65535 bytes. Mask bits 31 and 63 before counting. */
static void crypt_ctr(aes_ctx_t *ctx, const uint8_t *key, const uint8_t *tag,
                      uint8_t *p, uint16_t n)
{
    uint8_t counter[16], stream[16];
    memcpy(counter, tag, 16);
    counter[8] &= 0x7f;
    counter[12] &= 0x7f;
    aes_init(ctx, key + 16, 128);
    for (unsigned i = 0; i < n; ++i) {
        if ((i & 15U) == 0) {
            aes_encrypt_block(ctx, counter, stream);
            for (int j = 15; j >= 12; --j)
                if (++counter[j]) break;
        }
        p[i] ^= stream[i & 15U];
    }
}

/** Clear expanded keys even under optimization. */
static void clear_ctx(aes_ctx_t *ctx)
{
    volatile uint8_t *p = (volatile uint8_t *)ctx;
    for (unsigned i = 0; i < sizeof(*ctx); ++i) p[i] = 0;
}

void bl_seal(const uint8_t key[32], const uint8_t *aad, uint16_t an,
             uint8_t *data, uint16_t n, uint8_t tag[16])
{
    aes_ctx_t ctx;
    s2v(&ctx, key, aad, an, data, n, tag);
    crypt_ctr(&ctx, key, tag, data, n);
    clear_ctx(&ctx);
}

bool bl_open(const uint8_t key[32], const uint8_t *aad, uint16_t an,
             uint8_t *data, uint16_t n, const uint8_t tag[16])
{
    aes_ctx_t ctx;
    uint8_t check[16];
    volatile uint8_t diff = 0;
    crypt_ctr(&ctx, key, tag, data, n);
    s2v(&ctx, key, aad, an, data, n, check);
    clear_ctx(&ctx);
    for (unsigned i = 0; i < 16; ++i) diff |= check[i] ^ tag[i];
    if (diff) memset(data, 0, n);
    return diff == 0;
}
