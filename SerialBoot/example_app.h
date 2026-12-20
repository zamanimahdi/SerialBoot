/** @file example_app.h Application-side service adapter. */
#ifndef SERIALBOOT_EXAMPLE_APP_H
#define SERIALBOOT_EXAMPLE_APP_H
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
/** Call once after startup. Reads the boot number reserved by the bootloader. */
void service_init(void);
/** Cancel a partial frame after a UART error or loss of local permission. */
void service_error(void);
/** Pass received bytes from foreground code, with an unsigned millisecond clock.
 * A valid proof with service_allowed true resets the processor immediately. */
void service_rx(const uint8_t *data, size_t length, uint32_t ms, bool service_allowed);
/** Implement this in the application. Send count bytes synchronously and
 * release the half-duplex line after the final stop bit. */
void service_send(const uint8_t *bytes, size_t count);
#ifdef __cplusplus
}
#endif
#endif
