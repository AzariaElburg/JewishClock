#pragma once
// PC stand-in (jcclock): lwIP's raw API, as much as NetProbe.cpp's ping needs (sim/sim_net.cpp, 2026-12-14). An echo
// request gets an answer only with the clock's network having internet and the world's "ping" not blocked - on test
// clocks (JC_NET_CHECK_LOCAL) from the simulated world, nothing leaving this PC; on a clock "as out there" from the
// real address, pinged by the PC - handed to the pcb's receive callback from another thread holding the "core lock",
// as lwIP's own task does on the clock. The packet starts at its IPv4 header, as lwIP's raw pcb gets it.
#include "pbuf.h"
#include "dns.h"   // err_t, ip_addr_t
#include "udp.h"   // IP_ADDR4
struct raw_pcb;
typedef u8_t (*raw_recv_fn)(void* arg, struct raw_pcb* pcb, struct pbuf* p, const ip_addr_t* addr);
struct raw_pcb* raw_new(u8_t proto);
void  raw_recv(struct raw_pcb* pcb, raw_recv_fn recv, void* recv_arg);
err_t raw_sendto(struct raw_pcb* pcb, struct pbuf* p, const ip_addr_t* ipaddr);
void  raw_remove(struct raw_pcb* pcb);
