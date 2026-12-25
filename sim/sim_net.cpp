// =============================================================================
// sim_net.cpp - the full simulator's UDP and name lookup (jcclock): what lwIP
// does under the clock's NTPManager.cpp (its raw UDP API, its task, its name
// lookup), done by the PC for real. Packets go
// out only while the simulated clock is on a network with internet
// (Sim::wifiInternet); otherwise they are lost, as with no network.
// =============================================================================

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <cstdlib>
#include <winsock2.h>
#include <ws2tcpip.h>
#include <iphlpapi.h>
#include <icmpapi.h>
#include <lwip/dns.h>
#include <lwip/tcpip.h>
#include <lwip/udp.h>
#include <lwip/raw.h>
#include <lwip/priv/tcpip_priv.h>
#include <thread>
#include <chrono>
#include <vector>
#include <string>
#include <map>
#include <mutex>
#include <memory>
#include <algorithm>
#include <cstring>
#include "sim_clock.h"

// The tests' time server's port is known to the program AT ITS START (2026-12-22): JC_NTP_LOCAL_PORT, read here once, before
// the clock runs - its first question goes out seconds after the start, a port told later by /ntp-port (the old way, the only
// one) could arrive after it (the question then went to nothing - a drill's "restarted" part lost it, loop 3 pass 2).
// The environment is the supervisor's, inherited by every child it starts again after a crash, reset or power cut - the
// port survives those restarts too. /ntp-port still changes it while running (a drill's own, mid-run change - web_ui's
// DENY server); such a change does not survive a restart.
static int ntpLocalPortAtStart() {
    const char* v = getenv("JC_NTP_LOCAL_PORT");
    const int p = v ? atoi(v) : 0;
    return p > 0 && p < 65536 ? p : 0;
}
std::atomic<int> Sim::localNtpPort{ntpLocalPortAtStart()};

static void ensureWsa() { static bool done = false; if (!done) { WSADATA w; WSAStartup(MAKEWORD(2, 2), &w); done = true; } }

// Which name each address was looked up for (the world's "ntp:NAME" blocks one server).
static std::mutex g_namesLock;
static std::map<uint32_t, std::string> g_names;
static std::string nameOf(uint32_t ip) {
    std::lock_guard<std::mutex> lk(g_namesLock);
    auto it = g_names.find(ip);
    return it == g_names.end() ? std::string() : it->second;
}

// ── UDP: lwIP's raw API (2026-11-30) ──────────────────────────────────────────
// On the clock, lwIP's own task takes each packet from the Wi-Fi driver and calls the pcb's receive
// callback right then, holding lwIP's core lock; the clock's calls into lwIP (tcpip_api_call) take the
// same lock. Here: a PC socket per pcb, a thread per pcb waiting on it (lwIP's task, for this pcb), and
// one lock - a packet is handed over when it arrives, whatever the clock's main loop is doing.

// lwIP's core lock (LWIP_TCPIP_CORE_LOCKING, the clock's build): one at a time in lwIP's core.
static std::recursive_mutex g_coreLock;

err_t tcpip_api_call(tcpip_api_call_fn fn, struct tcpip_api_call_data* call) {
    std::lock_guard<std::recursive_mutex> lk(g_coreLock);
    return fn(call);
}

struct pbuf* pbuf_alloc(pbuf_layer, u16_t length, pbuf_type) {
    struct pbuf* p = (struct pbuf*)malloc(sizeof(struct pbuf) + length);
    if (!p) return nullptr;
    p->next = nullptr;
    p->payload = (uint8_t*)(p + 1);
    p->tot_len = p->len = length;
    return p;
}
u8_t pbuf_free(struct pbuf* p) { free(p); return p ? 1 : 0; }
err_t pbuf_take(struct pbuf* buf, const void* dataptr, u16_t len) {
    if (!buf || len > buf->tot_len) return ERR_ARG;
    memcpy(buf->payload, dataptr, len);
    return ERR_OK;
}
u16_t pbuf_copy_partial(const struct pbuf* p, void* dataptr, u16_t len, u16_t offset) {
    if (!p || offset >= p->tot_len) return 0;
    u16_t n = (u16_t)std::min<int>(len, p->tot_len - offset);
    memcpy(dataptr, (const uint8_t*)p->payload + offset, n);
    return n;
}

struct udp_pcb {
    SOCKET s = INVALID_SOCKET;
    udp_recv_fn recv = nullptr;
    void* arg = nullptr;
    std::atomic<bool> gone{false};
    std::atomic<bool> listening{false};
    std::atomic<uint32_t> relayFor{0};   // JC_NTP_RELAY: the address the clock asked (its answer is handed over as from there)
};
// Each pcb's state outlives udp_remove() while its thread still runs (shared with the thread).
static std::mutex g_pcbsLock;
static std::map<udp_pcb*, std::shared_ptr<udp_pcb>> g_pcbs;

struct udp_pcb* udp_new(void) {
    ensureWsa();
    SOCKET s = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (s == INVALID_SOCKET) return nullptr;
    auto pcb = std::make_shared<udp_pcb>();
    pcb->s = s;
    std::lock_guard<std::mutex> lk(g_pcbsLock);
    g_pcbs[pcb.get()] = pcb;
    return pcb.get();
}
// Not bound to `port`: binding on all interfaces makes Windows' firewall ask the user to allow the
// program (once per build - every version's is another program). The first sendto() picks a port by
// itself, and the server's answer comes back to it - all an NTP client needs.
err_t udp_bind(struct udp_pcb* pcb, const ip_addr_t*, u16_t) { return pcb ? ERR_OK : ERR_ARG; }
void udp_recv(struct udp_pcb* pcb, udp_recv_fn recv, void* recv_arg) { if (pcb) { pcb->recv = recv; pcb->arg = recv_arg; } }

// "lwIP's task" for one pcb: waits on its socket, hands each packet over as it arrives.
static void udpReceiveThread(std::shared_ptr<udp_pcb> pcb) {
    char buf[1500];
    while (!pcb->gone) {
        fd_set rd; FD_ZERO(&rd); FD_SET(pcb->s, &rd);
        timeval tv{0, 100 * 1000};   // a removed pcb's thread ends within this
        int r = select(0, &rd, nullptr, nullptr, &tv);
        if (pcb->gone) break;
        if (r <= 0) continue;
        sockaddr_in from{}; int fromLen = sizeof(from);
        int n = recvfrom(pcb->s, buf, sizeof(buf), 0, (sockaddr*)&from, &fromLen);
        if (n <= 0 || !Sim::wifiInternet()) continue;   // no internet on the clock's network: lost, as there
        ip_addr_t addr{}; addr.type = 0;
        addr.ip4.addr = from.sin_addr.s_addr;
        uint32_t relayed = pcb->relayFor;
        if (relayed && addr.ip4.addr == htonl(INADDR_LOOPBACK)) addr.ip4.addr = relayed;   // the relay's answer: as from the server asked
        struct pbuf* p = pbuf_alloc(PBUF_TRANSPORT, (u16_t)n, PBUF_RAM);
        if (!p) continue;
        memcpy(p->payload, buf, n);
        std::lock_guard<std::recursive_mutex> lk(g_coreLock);
        if (pcb->gone || !pcb->recv) { pbuf_free(p); continue; }
        pcb->recv(pcb->arg, pcb.get(), p, &addr, ntohs(from.sin_port));   // the callback frees it, as lwIP's
    }
    closesocket(pcb->s);
}

err_t udp_sendto(struct udp_pcb* pcb, struct pbuf* p, const ip_addr_t* dst_ip, u16_t dst_port) {
    if (!pcb || !p || !dst_ip) return ERR_ARG;
    if (!Sim::wifiInternet()) return ERR_OK;   // lost on the way, as with no network
    const uint32_t toIp = dst_ip->ip4.addr;
    // NTP blocked (the world's "blocked"): the packet goes out and never gets an answer - as with a
    // router dropping port 123. "ntp:NAME": only the server looked up by that name (the address it got).
    if (dst_port == 123 && (Sim::serviceBlocked("ntp") || Sim::serviceBlocked("ntp:" + nameOf(toIp)))) return ERR_OK;
    uint16_t port = dst_port;
    uint32_t ip = toIp;
    if (port == 123 && (toIp & 0xFF) == 127 && Sim::localNtpPort > 0) port = (uint16_t)Sim::localNtpPort.load();   // the tests' time server
    // A test run's own time server (sim/time_relay.py, 2026-11-21): every other time question goes there,
    // not to pool.ntp.org & co - dozens of test clocks from one home address got it rate-limited.
    static const int relay = getenv("JC_NTP_RELAY") ? atoi(getenv("JC_NTP_RELAY")) : 0;
    // Only for a time server's name (pool.ntp.org, time.cloudflare.com, time.windows.com...): a question
    // to anything else (example.com) goes out and gets the real nothing - the server check must see that.
    const std::string asked = nameOf(toIp);
    const bool timeServer = asked.find("ntp") != std::string::npos || asked.rfind("time.", 0) == 0;
    uint32_t relayFor = 0;   // per question: a stale one made a local test server's answer look as if from the last relayed name (2026-11-22)
    if (port == 123 && (toIp & 0xFF) != 127 && relay > 0 && timeServer) {
        relayFor = toIp;
        port = (uint16_t)relay;
        ip = htonl(INADDR_LOOPBACK);
    }
    pcb->relayFor = relayFor;
    sockaddr_in to{}; to.sin_family = AF_INET; to.sin_port = htons(port); to.sin_addr.s_addr = ip;   // lwIP order = network order
    int n = sendto(pcb->s, (const char*)p->payload, p->tot_len, 0, (sockaddr*)&to, sizeof(to));
    if (n > 0 && !pcb->listening.exchange(true)) {   // it has a port now: its answers can come
        std::shared_ptr<udp_pcb> sp;
        { std::lock_guard<std::mutex> lk(g_pcbsLock); auto it = g_pcbs.find(pcb); if (it != g_pcbs.end()) sp = it->second; }
        if (sp) std::thread(udpReceiveThread, sp).detach();
    }
    return n > 0 ? ERR_OK : ERR_MEM;
}

void udp_remove(struct udp_pcb* pcb) {
    if (!pcb) return;
    std::shared_ptr<udp_pcb> sp;
    { std::lock_guard<std::mutex> lk(g_pcbsLock); auto it = g_pcbs.find(pcb); if (it == g_pcbs.end()) return; sp = it->second; g_pcbs.erase(it); }
    sp->gone = true;   // no callback after this (checked under the core lock)
    if (!sp->listening) closesocket(sp->s);   // else its thread closes it on its way out
}

// ── Ping: lwIP's raw ICMP (2026-12-14, NetProbe.cpp) ──────────────────────────
// An echo request gets an answer only while the clock's network has internet and the world's "ping" isn't blocked.
// Test clocks (JC_NET_CHECK_LOCAL, with the time relay - as their web check): answered by the simulated world after
// a round trip's time, nothing leaves this PC. A clock "as out there" (a drill on the real time servers, the work and
// family clocks): the PC pings the address for real (Windows' IcmpSendEcho) - answered only if it answers, as the web
// check went to Google for real before. Either way the reply carries the request's id, sequence and data back, its
// IPv4 header in front (as lwIP's raw pcb gets a packet), through the pcb's receive callback on another thread
// holding the core lock.
static const int PING_ROUND_TRIP_MS = 30;   // a home network's typical round trip to a public server
// Longer than the clock's own wait (NetHealth PING_WAIT_MS): the clock decides, not this stand-in. Like a real ping it
// knows no number of the clock's: sim/nudged_build.py STAND_IN_RELATIONS stops a build whose nudged wait reaches this.
static const DWORD REAL_PING_TIMEOUT_MS = 4000;
static const size_t IPV4_HEADER_BYTES = 20;
static const uint8_t ICMP_TYPE_ECHO_REQUEST = 8, ICMP_TYPE_ECHO_REPLY = 0, IP_PROTOCOL_ICMP = 1, PING_TTL = 64;

// The PC's real ping of `addr` (network order) with `data`: true if it answered within REAL_PING_TIMEOUT_MS.
static bool realPingAnswers(uint32_t addr, const std::vector<uint8_t>& data) {
    HANDLE h = IcmpCreateFile();
    if (h == INVALID_HANDLE_VALUE) return false;
    std::vector<uint8_t> out(sizeof(ICMP_ECHO_REPLY) + data.size() + 8 + 64);
    DWORD n = IcmpSendEcho(h, (IPAddr)addr, (LPVOID)(data.empty() ? nullptr : data.data()), (WORD)data.size(), nullptr,
                           out.data(), (DWORD)out.size(), REAL_PING_TIMEOUT_MS);
    IcmpCloseHandle(h);
    ICMP_ECHO_REPLY rep;
    memcpy(&rep, out.data(), sizeof(rep));
    return n > 0 && rep.Status == IP_SUCCESS;
}
struct raw_pcb {
    raw_recv_fn recv = nullptr;
    void* arg = nullptr;
    std::atomic<bool> gone{false};
};
static std::mutex g_rawLock;
static std::map<raw_pcb*, std::shared_ptr<raw_pcb>> g_raws;

static uint16_t icmpChecksum(const uint8_t* p, size_t n) {   // RFC 1071
    uint32_t sum = 0;
    for (size_t i = 0; i + 1 < n; i += 2) sum += (uint32_t)((p[i] << 8) | p[i + 1]);
    if (n & 1) sum += (uint32_t)(p[n - 1] << 8);
    while (sum >> 16) sum = (sum & 0xFFFF) + (sum >> 16);
    return (uint16_t)~sum;
}

struct raw_pcb* raw_new(u8_t) {
    auto pcb = std::make_shared<raw_pcb>();
    std::lock_guard<std::mutex> lk(g_rawLock);
    g_raws[pcb.get()] = pcb;
    return pcb.get();
}
void raw_recv(struct raw_pcb* pcb, raw_recv_fn recv, void* recv_arg) { if (pcb) { pcb->recv = recv; pcb->arg = recv_arg; } }
err_t raw_sendto(struct raw_pcb* pcb, struct pbuf* p, const ip_addr_t* ipaddr) {
    if (!pcb || !p || !ipaddr) return ERR_ARG;
    if (!Sim::wifiInternet() || Sim::worldBlocks("ping")) return ERR_OK;   // lost on the way, or dropped by a filter
    const uint8_t* q = (const uint8_t*)p->payload;
    if (p->tot_len < 8 || q[0] != ICMP_TYPE_ECHO_REQUEST) return ERR_OK;      // only echo requests get an answer
    std::shared_ptr<raw_pcb> sp;
    { std::lock_guard<std::mutex> lk(g_rawLock); auto it = g_raws.find(pcb); if (it == g_raws.end()) return ERR_ARG; sp = it->second; }
    std::vector<uint8_t> reply(IPV4_HEADER_BYTES + p->tot_len, 0);
    reply[0] = 0x45;   // IPv4, a 20-byte header
    reply[8] = PING_TTL;
    reply[9] = IP_PROTOCOL_ICMP;
    memcpy(&reply[12], &ipaddr->ip4.addr, 4);   // from the address asked
    memcpy(&reply[IPV4_HEADER_BYTES], q, p->tot_len);
    uint8_t* m = &reply[IPV4_HEADER_BYTES];
    m[0] = ICMP_TYPE_ECHO_REPLY;
    m[2] = m[3] = 0;
    uint16_t sum = icmpChecksum(m, p->tot_len);
    m[2] = (uint8_t)(sum >> 8); m[3] = (uint8_t)sum;
    ip_addr_t from = *ipaddr;
    static const bool local = getenv("JC_NET_CHECK_LOCAL") != nullptr;
    std::vector<uint8_t> data(q + 8, q + p->tot_len);   // the request's own data, sent for real as it is
    std::thread([sp, reply, from, data] {
        if (local) std::this_thread::sleep_for(std::chrono::milliseconds(PING_ROUND_TRIP_MS));
        else if (!realPingAnswers(from.ip4.addr, data)) return;   // the real address didn't answer: nothing comes back
        if (!Sim::wifiInternet()) return;   // the network went meanwhile: lost
        struct pbuf* r = pbuf_alloc(PBUF_IP, (u16_t)reply.size(), PBUF_RAM);
        if (!r) return;
        memcpy(r->payload, reply.data(), reply.size());
        std::lock_guard<std::recursive_mutex> lk(g_coreLock);
        if (sp->gone || !sp->recv || !sp->recv(sp->arg, sp.get(), r, &from)) pbuf_free(r);   // not eaten: lwIP frees it
    }).detach();
    return ERR_OK;
}
void raw_remove(struct raw_pcb* pcb) {
    if (!pcb) return;
    std::lock_guard<std::mutex> lk(g_rawLock);
    auto it = g_raws.find(pcb);
    if (it == g_raws.end()) return;
    it->second->gone = true;   // no callback after this (checked under the core lock)
    g_raws.erase(it);
}

// ── lwIP's task and name lookup ───────────────────────────────────────────────
err_t tcpip_callback(tcpip_callback_fn fn, void* ctx) {
    std::thread([fn, ctx] { fn(ctx); }).detach();
    return ERR_OK;
}
// A test run's name stand-in (sim/name_stand_in.py, JC_NAME_STAND_IN = its UDP port, 2026-12-14): the name's
// real address, looked up once on the PC and kept - not this PC's resolver at this moment (its Wi-Fi dropping
// cost every test clock its time servers). true + addr (network order) = an address; true + 0 = none; false =
// no stand-in, or it gave no answer within NAME_STAND_IN_WAIT_MS (then the PC's own resolver, as without one).
static const int NAME_STAND_IN_WAIT_MS = 10000;   // a real lookup the stand-in makes takes well under this
static bool nameFromStandIn(const std::string& host, uint32_t& addr) {
    static const int port = getenv("JC_NAME_STAND_IN") ? atoi(getenv("JC_NAME_STAND_IN")) : 0;
    if (port <= 0) return false;
    SOCKET s = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (s == INVALID_SOCKET) return false;
    DWORD wait = NAME_STAND_IN_WAIT_MS;
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, (const char*)&wait, sizeof(wait));
    sockaddr_in to{}; to.sin_family = AF_INET; to.sin_port = htons((u_short)port); to.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    char buf[64];
    int n = -1;
    if (sendto(s, host.c_str(), (int)host.size(), 0, (sockaddr*)&to, sizeof(to)) > 0)
        n = recv(s, buf, (int)sizeof(buf) - 1, 0);
    closesocket(s);
    if (n <= 0) return false;
    buf[n] = 0;
    addr = 0;
    if (strcmp(buf, "none") != 0 && inet_pton(AF_INET, buf, &addr) != 1) return false;
    return true;
}
// lwIP's name servers (2026-12-18), as esp-lwip (ESP-IDF 5.5.5) keeps and asks them: three slots; the network's DHCP
// clears the first two at a lease's start and fills the first (the router's), never the third. A lookup starts at
// the first set slot; a silent server is given up after its tries (DNS_MAX_RETRIES 4: about 7 s) for the next set
// one. The world's "dns" (2026-12-14): the network's own name service doesn't answer; "outside_dns": the network lets
// no outside name service through (the clock's backups, Config.h BACKUP_NAME_SERVERS). Both: no name answers.
static const int NAME_SERVER_SILENT_GIVE_UP_MS = 7000;
static std::mutex g_dnsLock;
static ip_addr_t  g_dnsServers[DNS_MAX_SERVERS] = {};
static bool       g_dnsOwn[DNS_MAX_SERVERS] = {};   // given by the network's DHCP (its own name service)
void dns_setserver(uint8_t numdns, const ip_addr_t* dnsserver) {
    std::lock_guard<std::mutex> lk(g_dnsLock);
    if (numdns >= DNS_MAX_SERVERS) return;   // lwIP ignores a slot it hasn't
    g_dnsServers[numdns] = dnsserver ? *dnsserver : ip_addr_t{};
    g_dnsOwn[numdns] = false;
}
const ip_addr_t* dns_getserver(uint8_t numdns) {
    static ip_addr_t copy[DNS_MAX_SERVERS];
    std::lock_guard<std::mutex> lk(g_dnsLock);
    if (numdns >= DNS_MAX_SERVERS) { static ip_addr_t none{}; return &none; }
    copy[numdns] = g_dnsServers[numdns];
    return &copy[numdns];
}
void Sim::dhcpGaveNameServer() {
    std::lock_guard<std::mutex> lk(g_dnsLock);
    for (int i = 0; i < DNS_MAX_SERVERS; i++) {
        if (i == DNS_FALLBACK_SERVER_INDEX) continue;   // dns_clear_servers(keep_fallback = true)
        g_dnsServers[i] = ip_addr_t{};
        g_dnsOwn[i] = false;
    }
    in_addr router{};
    inet_pton(AF_INET, "192.168.1.1", &router);   // the router's own address: its value doesn't matter, only that it is the network's
    g_dnsServers[0].ip4.addr = router.s_addr;
    g_dnsOwn[0] = true;
}
bool Sim::nameServersAnswer(uint64_t& tookMs) {
    tookMs = 0;
    ip_addr_t servers[DNS_MAX_SERVERS];
    bool own[DNS_MAX_SERVERS];
    {
        std::lock_guard<std::mutex> lk(g_dnsLock);
        for (int i = 0; i < DNS_MAX_SERVERS; i++) { servers[i] = g_dnsServers[i]; own[i] = g_dnsOwn[i]; }
    }
    for (int i = 0; i < DNS_MAX_SERVERS; i++) {
        if (ip_addr_isany(&servers[i])) continue;   // ESP_DNS: empty slots skipped
        if (!Sim::worldBlocks(own[i] ? "dns" : "outside_dns")) return true;
        tookMs += NAME_SERVER_SILENT_GIVE_UP_MS;
    }
    return false;
}
err_t dns_gethostbyname_addrtype(const char* hostname, ip_addr_t* addr, dns_found_callback found, void* arg, uint8_t) {
    if (!hostname || !found) return ERR_ARG;
    ensureWsa();
    std::string host = hostname;
    // A dotted address is answered at once, from the text - no question asked (lwIP's ipaddr_aton(): ERR_OK)
    in_addr numeric{};
    if (addr && inet_pton(AF_INET, hostname, &numeric) == 1) {
        addr->ip4.addr = numeric.s_addr;
        addr->type = 0;
        { std::lock_guard<std::mutex> lk(g_namesLock); g_names[numeric.s_addr] = host; }
        return ERR_OK;
    }
    std::thread([host, found, arg] {
        if (!Sim::wifiInternet()) { found(host.c_str(), nullptr, arg); return; }
        uint64_t silentMs = 0;
        const bool answers = Sim::nameServersAnswer(silentMs);
        if (silentMs) std::this_thread::sleep_for(std::chrono::milliseconds(silentMs));   // each silent server's tries
        if (!answers) { found(host.c_str(), nullptr, arg); return; }
        ip_addr_t ip{}; ip.type = 0;
        uint32_t kept = 0;
        if (nameFromStandIn(host, kept)) {
            if (!kept) { found(host.c_str(), nullptr, arg); return; }
            ip.ip4.addr = kept;
            { std::lock_guard<std::mutex> lk(g_namesLock); g_names[ip.ip4.addr] = host; }
            found(host.c_str(), &ip, arg);
            return;
        }
        addrinfo hints{}; hints.ai_family = AF_INET; hints.ai_socktype = SOCK_DGRAM;
        addrinfo* res = nullptr;
        if (getaddrinfo(host.c_str(), nullptr, &hints, &res) != 0 || !res) { found(host.c_str(), nullptr, arg); return; }
        sockaddr_in sin;   // copied out: AF_INET asked, so it is one (a cast reads as raising the alignment)
        memcpy(&sin, res->ai_addr, sizeof(sin));
        ip.ip4.addr = sin.sin_addr.s_addr;
        freeaddrinfo(res);
        { std::lock_guard<std::mutex> lk(g_namesLock); g_names[ip.ip4.addr] = host; }
        found(host.c_str(), &ip, arg);
    }).detach();
    return ERR_INPROGRESS;
}
err_t dns_gethostbyname(const char* hostname, ip_addr_t* addr, dns_found_callback found, void* arg) {
    return dns_gethostbyname_addrtype(hostname, addr, found, arg, LWIP_DNS_ADDRTYPE_IPV4);
}
