/** @file bl_app.h Optional authenticated service-mode listener for running firmware.
 * C99, no heap, no HAL, one context per UART. The application owns the UART,
 * its buffers and the policy that authorizes a reset. */
#ifndef BL_APP_H
#define BL_APP_H
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
/** Parser state. Treat members as private and initialize with bl_app_init(). */
typedef struct {
    const uint8_t *key;
    uint32_t last_ms;
    uint8_t window[36];
    uint8_t used;
    uint8_t identity[16], reply[36];
    bool pending, consumed;
} bl_app_t;

/** Start or reset the listener. Does not touch UART, flash or interrupts.
 * @param ctx Dedicated caller-owned storage, valid until the last feed.
 * @param key Independent 32-byte transport key. Storage must outlive ctx.
 * @param identity 12-byte device UID followed by the current nonzero LE32 boot
 * number from the resident bootloader. Copied. Call only once per boot.
 * @return false for NULL inputs or unavailable boot number. Fails closed. */
bool bl_app_init(bl_app_t *ctx, const uint8_t key[32], const uint8_t identity[16]);

/** Clear partial input and pending reply after line errors or leaving service
 * mode. Does not restore a consumed authorization. NULL is harmless. */
void bl_app_reset_rx(bl_app_t *ctx);

/** Copy one pending challenge reply to out[36] and consume it. Call after
 * each bl_app_feed and send exactly 36 bytes if true. Never changes the UART.
 * @return false if nothing is pending or either pointer is NULL. */
bool bl_app_take_reply(bl_app_t *ctx, uint8_t out[36]);

/** Inspect received bytes from any UART or DMA queue, in order, in foreground.
 * @param ctx Initialized context. Do not feed concurrently or from an ISR.
 * @param bytes Read-only input. The caller retains ownership.
 * @param n Number of bytes. Zero is permitted.
 * @param now_ms Current unsigned millisecond clock. Gaps over 200 ms discard
 * partial frames. Pass timestamps reflecting reception if using a queue.
 * @return true once a valid wake was recognized. Stops at that frame. No reset
 * or output occurs. Check local service permission before calling bootloader_enter().
 * A valid proof is consumed once for this boot. Queries are read-only.
 * Use bl_app_reset_rx on UART errors. Keep service mode locally gated. */
bool bl_app_feed(bl_app_t *ctx, const uint8_t *bytes, size_t n, uint32_t now_ms);
#ifdef __cplusplus
}
#endif
#endif
