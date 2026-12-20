/** @file bl_port.h Hardware contract for one memory-mapped Cortex-M target.
 * Implement these hooks in the board project. No vendor headers are required.
 * All time intervals use unsigned milliseconds and tolerate wrap-around.
 */
#ifndef BL_PORT_H
#define BL_PORT_H
#include <stdint.h>
#include <stdbool.h>
#ifdef __cplusplus
extern "C" {
#endif
/** Return monotonic milliseconds. Called in both foreground and receive ISR. */
uint32_t bl_millis(void);
/** Mask the RX interrupt and return the previous mask for bl_unlock(). */
uint32_t bl_lock(void);
/** Restore the exact previous interrupt mask, including a disabled state. */
void bl_unlock(uint32_t state);
/** Enable reception after the frame parser has been initialized. */
void bl_listen(void);
/** Transmit n bytes synchronously, including the last stop bit. Release the bus
 * before returning. Use a bounded timeout for disconnected hardware. */
void bl_send(const uint8_t *bytes, uint16_t n);
/** Set the status LED. May be a no-op on boards without one. */
void bl_indicator(bool on);
/** Refresh the watchdog if active. Must be safe during page erase loops. */
void bl_watchdog(void);
/** Fill exactly 12 bytes with a stable unique board ID, identical to the wake listener. */
void bl_uid(uint8_t out[12]);
/** Consume and clear the reset mailbox. Return 1 to stay, 2 to start, 0 otherwise. */
uint32_t bl_request(void);
/** Set the start request and reset. This function must never return. */
void bl_restart_app(void);
/** Switch to the validated application at BL_APP_ADDRESS before peripheral init.
 * Pass bl_epoch to the application if using the optional wake listener.
 * Set the vector base and MSP and branch to the Thumb reset handler. Never return. */
void jump_to_app(void);
/** Erase and verify one page at aligned address. Return true only on success.
 * This and bl_write must work before peripheral setup, on the reset clock. */
bool bl_erase(uint32_t address);
/** Write n bytes and verify by readback. The address is 8-byte aligned.
 * Pad the final partial write with erased bytes. Return true only on success. */
bool bl_write(uint32_t address, const uint8_t *data, uint32_t n);
#ifdef __cplusplus
}
#endif
#endif
