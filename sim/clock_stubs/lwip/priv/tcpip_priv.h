#pragma once
// PC stand-in (jcclock): lwIP's synchronous call into its core (sim/sim_net.cpp). The clock's build has
// LWIP_TCPIP_CORE_LOCKING: tcpip_api_call() takes the core lock and runs `fn` in the caller's task -
// here the same, one lock shared with the raw UDP stand-in's receive threads (lwip/udp.h).
#include "../tcpip.h"
struct tcpip_api_call_data { int unused_; };
typedef err_t (*tcpip_api_call_fn)(struct tcpip_api_call_data* call);
err_t tcpip_api_call(tcpip_api_call_fn fn, struct tcpip_api_call_data* call);
