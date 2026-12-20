/** @file bl_epoch.h Persistent boot number for replay protection. */
#ifndef BL_EPOCH_H
#define BL_EPOCH_H
#include <stdint.h>
/** Reserve and verify one new boot number. Call exactly once per reset before
 * allowing commands or starting the application. Zero means storage failure. */
uint32_t bl_epoch_reserve(void);
/** Last reserved boot number. Zero disables all authenticated operations. */
extern uint32_t bl_epoch;
#endif
