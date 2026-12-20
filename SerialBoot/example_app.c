/** @file example_app.c Minimal foreground integration for STM32G030.
 * Build with serialboot_app, Core/Inc, your CMSIS main.h and the private
 * link_key.h. The firmware encryption key is never needed by this application. */
#include "example_app.h"
#include "bl_app.h"
#include "boot_request.h"
#include "link_key.h"
#include <string.h>


static bl_app_t listener;
static const uint8_t transport_key[] = BL_LINK_KEY;
_Static_assert(sizeof(transport_key) == 32, "Invalid link key");

/** Call once on startup. Reserve the final eight bytes of RAM in both images. No UART is reconfigured. */
void service_init(void)
{
    uint8_t identity[16];
    uint32_t epoch = *(volatile uint32_t *)(BOOT_REQUEST_ADDRESS - 4U);
    memcpy(identity, (const void *)UID_BASE, 12);
    memcpy(identity + 12, &epoch, 4);
    (void)bl_app_init(&listener, transport_key, identity);
}

/** Discard a partial wake frame after any receiver fault. */
void service_error(void)
{
    bl_app_reset_rx(&listener);
}

/** Call from the main loop for each chunk drained from the selected UART.
 * @param data Received bytes, still owned by the application.
 * @param length Number of valid bytes.
 * @param ms Unsigned millisecond clock.
 * @param service_allowed Local maintenance switch active and outputs already
 * in a safe state. A valid wake then resets immediately and never returns. */
void service_rx(const uint8_t *data, size_t length, uint32_t ms, bool service_allowed)
{
    if (!service_allowed) {
        service_error();
        return;
    }
    uint8_t reply[36];
    if (bl_app_feed(&listener, data, length, ms)) bootloader_enter();
    if (bl_app_take_reply(&listener, reply)) service_send(reply, sizeof(reply));
}
