#pragma once
// PC stand-in (jcclock): lwIP's packet buffer - one piece (PBUF_RAM never chains), as much as
// NTPManager.cpp's raw UDP needs (sim/sim_net.cpp).
#include <cstdint>
#include "dns.h"   // err_t
typedef uint16_t u16_t;
typedef uint8_t  u8_t;
typedef enum { PBUF_TRANSPORT = 74, PBUF_IP = 54 } pbuf_layer;   // PBUF_IP: room for the IP header (NetProbe's ping)
typedef enum { PBUF_RAM = 0x0280 } pbuf_type;
struct pbuf {
    struct pbuf* next;
    void*        payload;
    u16_t        tot_len;
    u16_t        len;
};
struct pbuf* pbuf_alloc(pbuf_layer l, u16_t length, pbuf_type type);
u8_t  pbuf_free(struct pbuf* p);
err_t pbuf_take(struct pbuf* buf, const void* dataptr, u16_t len);
u16_t pbuf_copy_partial(const struct pbuf* p, void* dataptr, u16_t len, u16_t offset);
