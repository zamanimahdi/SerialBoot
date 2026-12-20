/** @file bl_app.c Streaming service-mode listener. */
#include "bl_app.h"
#include "bl_siv.h"
#include <string.h>

bool bl_app_init(bl_app_t *ctx, const uint8_t key[32], const uint8_t identity[16])
{
    if (!ctx) return false;
    memset(ctx, 0, sizeof(*ctx));
    if (!key || !identity || !(identity[12] | identity[13] | identity[14] | identity[15])) return false;
    memcpy(ctx->identity, identity, 16);
    ctx->key = key;
    return true;
}

void bl_app_reset_rx(bl_app_t *ctx)
{
    if (!ctx) return;
    ctx->used = 0;
    ctx->pending = false;
}

bool bl_app_take_reply(bl_app_t *ctx, uint8_t out[36])
{
    if (!ctx || !out || !ctx->pending) return false;
    memcpy(out, ctx->reply, 36);
    ctx->pending = false;
    return true;
}

bool bl_app_feed(bl_app_t *ctx, const uint8_t *bytes, size_t n, uint32_t now_ms)
{
    static const uint8_t prefix[] = {0xb7, 0x54, 0xa1};
    if (!ctx || !ctx->key || ctx->consumed || !bytes || !n) return false;
    if (now_ms - ctx->last_ms > 200U) ctx->used = 0;
    ctx->last_ms = now_ms;
    while (n--) {
        ctx->window[ctx->used++] = *bytes++;
        if (ctx->used < sizeof(ctx->window)) continue;
        if (memcmp(ctx->window, prefix, sizeof(prefix)) == 0) {
            uint8_t body[16];
            memcpy(body, ctx->window + 20, sizeof(body));
            if (ctx->window[3] == 0xd0 &&
                bl_open(ctx->key, (const uint8_t *)"WQ3", 3, body, 16, ctx->window+4)) {
                uint8_t aad[19] = {'W', 'R', '3'};
                memcpy(aad+3, ctx->window+4, 16);
                memcpy(ctx->reply, prefix, 3);
                ctx->reply[3] = 0xd1;
                memcpy(ctx->reply+20, ctx->identity, 16);
                bl_seal(ctx->key, aad, sizeof(aad), ctx->reply+20, 16, ctx->reply+4);
                ctx->pending = true;
                ctx->used = 0;
                continue;
            }
            if (ctx->window[3] == 0xd2 &&
                bl_open(ctx->key, (const uint8_t *)"WP3", 3, body, 16, ctx->window+4) &&
                !memcmp(body, ctx->identity, 16)) {
                ctx->consumed = true;
                bl_app_reset_rx(ctx);
                return true;
            }
        }
        /* Keep overlapping candidates, including a new preamble after noise. */
        memmove(ctx->window, ctx->window+1, --ctx->used);
    }
    return false;
}
