/** @file bl_siv.h RFC 5297 AES-SIV with two AES-128 keys and one AAD component. */
#ifndef BL_SIV_H
#define BL_SIV_H
#include <stdbool.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
/** Encrypt in place. key is 32 independent random bytes, aad[an] is authenticated,
 * data[n] is writable. tag must point to a separate 16-byte output. All pointers
 * must be valid and non-overlapping. No heap or global state is used. */
void bl_seal(const uint8_t key[32], const uint8_t *aad, uint16_t an,
             uint8_t *data, uint16_t n, uint8_t tag[16]);
/** Verify and decrypt in place using the same arguments as bl_seal.
 * @return true on success. On failure data is cleared and must be discarded. */
bool bl_open(const uint8_t key[32], const uint8_t *aad, uint16_t an,
             uint8_t *data, uint16_t n, const uint8_t tag[16]);
#ifdef __cplusplus
}
#endif
#endif
