/** @file bl_epoch.c Two-page append-only journal. No writes on serial input.
 * A slot is one independently programmed double word. A record is committed
 * only when both halves match. An interrupted write occupies its slot forever
 * until page rotation. Never erase the page holding the highest committed ID.
 */
#include "defines.h"
#include "bl_epoch.h"
#include "bl_port.h"

uint32_t bl_epoch;
#if !BL_TEST_LEGACY
typedef struct { uint32_t number, inverse; } record_t;
_Static_assert(sizeof(record_t) == 8 && BL_FLASH_PAGE_SIZE % 8 == 0, "Invalid journal geometry");

uint32_t bl_epoch_reserve(void)
{
    const uint32_t base = BL_EPOCH_ADDRESS;
    const uint32_t slots = BL_FLASH_PAGE_SIZE / sizeof(record_t);
    uint32_t high = 0, active = 0, used[2] = {0, 0};
    for (uint32_t page = 0; page < 2; ++page) {
        const volatile record_t *records =
            (const volatile record_t *)(base + page * BL_FLASH_PAGE_SIZE);
        for (uint32_t i = 0; i < slots; ++i) {
            uint32_t n = records[i].number, inv = records[i].inverse;
            if (n == UINT32_MAX && inv == UINT32_MAX) continue;
            used[page] = i + 1;
            if (n > high && n == ~inv) {
                high = n;
                active = page;
            }
        }
    }
    if (high == UINT32_MAX) return 0;
    /* Blank storage is factory state. Refuse ambiguous nonblank storage
       without any committed record, including legacy code in the journal. */
    if (!high && (used[0] || used[1])) return 0;
    if (used[active] == slots) {
        active ^= 1U;
        if (!bl_erase(base + active * BL_FLASH_PAGE_SIZE)) return 0;
        used[active] = 0;
    }
    uint32_t address = base + active * BL_FLASH_PAGE_SIZE + used[active] * sizeof(record_t);
    record_t next = {high + 1U, ~(high + 1U)};
    if (!bl_write(address, (const uint8_t *)&next, sizeof(next))) return 0;
    const volatile record_t *saved = (const volatile record_t *)address;
    if (saved->number != next.number || saved->inverse != next.inverse) return 0;
    return next.number;
}
#endif
