#pragma once
// PC stand-in (jcclock): lwIP's raw UDP (sim/sim_net.cpp) - a PC socket per pcb. Each packet that
// comes in is handed to the pcb's receive callback AS IT ARRIVES, from another thread holding the
// "core lock" (sim's tcpip_api_call), as lwIP's own task hands it over on the clock - never when
// the main loop gets round to asking. Nothing goes out or comes in while the simulated clock's
// network has no internet (Sim::wifiInternet), as on the clock.
#include "pbuf.h"
#include "dns.h"   // ip_addr_t
#define IP4_ADDR(ipaddr, a, b, c, d) ((ipaddr)->addr = (uint32_t)(a) | ((uint32_t)(b) << 8) | ((uint32_t)(c) << 16) | ((uint32_t)(d) << 24))
#define IP_ADDR4(ipaddr, a, b, c, d) do { IP4_ADDR(ip_2_ip4(ipaddr), a, b, c, d); (ipaddr)->type = 0; } while (0)
#define IP4_ADDR_ANY ((const ip_addr_t*)nullptr)   // bound to every address (the stand-in binds nothing, see udp_bind)
struct udp_pcb;
typedef void (*udp_recv_fn)(void* arg, struct udp_pcb* pcb, struct pbuf* p, const ip_addr_t* addr, u16_t port);
struct udp_pcb* udp_new(void);
err_t udp_bind(struct udp_pcb* pcb, const ip_addr_t* ipaddr, u16_t port);
void  udp_recv(struct udp_pcb* pcb, udp_recv_fn recv, void* recv_arg);
err_t udp_sendto(struct udp_pcb* pcb, struct pbuf* p, const ip_addr_t* dst_ip, u16_t dst_port);
void  udp_remove(struct udp_pcb* pcb);
