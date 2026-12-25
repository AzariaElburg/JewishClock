#include "NetProbe.h"
#include "Config.h"
#include "Uptime.h"
#include "DiagnosticLog.h"
#include "NetHealth.h"
#include "Texts.h"
#include <Arduino.h>
#include <esp_system.h>   // esp_random(): the ping's own marks
#include <lwip/raw.h>
#include <lwip/pbuf.h>
#include <lwip/dns.h>
#include <lwip/tcpip.h>
#include <lwip/priv/tcpip_priv.h>   // tcpip_api_call() - as NTPManager's StampedUdp
#include <atomic>
#include <string.h>

// === TUNABLES ===  (rule: see Config.h header)
static const int64_t TASK_POLL_MS = 10;   // the download task looks for the ping's or the name's answer this often

namespace {
// ── The ping (lwIP's raw ICMP) ────────────────────────────────────────────────
// Every lwIP call under lwIP's core lock (tcpip_api_call); the receive callback runs on lwIP's task and only sets
// an atomic. Other ICMP packets are left to lwIP (not "eaten").
const char* const PING_ADDRESSES[] = INTERNET_PING_ADDRESSES;
const int PING_ADDRESS_COUNT = (int)(sizeof PING_ADDRESSES / sizeof PING_ADDRESSES[0]);
const size_t PING_MARK_BYTES = 8;
const size_t ICMP_HEADER_BYTES = 8;
const uint8_t ICMP_ECHO_REQUEST = 8, ICMP_ECHO_REPLY = 0;
const uint8_t IP_PROTOCOL_ICMP = 1;   // IANA's protocol number
const size_t IPV4_HEADER_MIN_BYTES = 20, IPV4_HEADER_MAX_BYTES = 60;

struct raw_pcb*      s_pingPcb = nullptr;          // only under lwIP's core lock; kept open once made
ip_addr_t            s_pingTo[PING_ADDRESS_COUNT];
std::atomic<bool>    s_pingOpen{false};            // a round is waiting for its reply
std::atomic<int>     s_pingFrom{-1};               // which address answered this round (-1: none yet)
uint16_t             s_pingId = 0, s_pingSeq = 0;   // this round's - written before the send (lwIP's call orders it)
uint8_t              s_pingMark[PING_MARK_BYTES];

struct PingCall {
    struct tcpip_api_call_data call;   // first: lwIP hands this pointer back
    err_t err = ERR_OK;                // the last failed send's
    int   sent = 0;
};

uint16_t internetChecksum(const uint8_t* p, size_t n) {   // RFC 1071
    uint32_t sum = 0;
    for (size_t i = 0; i + 1 < n; i += 2) sum += (uint32_t)((p[i] << 8) | p[i + 1]);
    if (n & 1) sum += (uint32_t)(p[n - 1] << 8);
    while (sum >> 16) sum = (sum & 0xFFFF) + (sum >> 16);
    return (uint16_t)~sum;
}

u8_t pingArrived(void*, struct raw_pcb*, struct pbuf* p, const ip_addr_t* addr) {   // lwIP's task
    if (!s_pingOpen.load() || !addr || !IP_IS_V4(addr)) return 0;
    uint8_t b[IPV4_HEADER_MAX_BYTES + ICMP_HEADER_BYTES + PING_MARK_BYTES];
    u16_t n = pbuf_copy_partial(p, b, sizeof b, 0);   // an IPv4 raw pcb gets the packet from its IP header on
    if (n < IPV4_HEADER_MIN_BYTES) return 0;
    size_t ihl = (size_t)(b[0] & 0x0F) * 4;
    if (ihl < IPV4_HEADER_MIN_BYTES || n < ihl + ICMP_HEADER_BYTES + PING_MARK_BYTES) return 0;
    const uint8_t* m = b + ihl;
    if (m[0] != ICMP_ECHO_REPLY || m[1] != 0) return 0;
    if ((uint16_t)((m[4] << 8) | m[5]) != s_pingId || (uint16_t)((m[6] << 8) | m[7]) != s_pingSeq) return 0;
    if (memcmp(m + ICMP_HEADER_BYTES, s_pingMark, PING_MARK_BYTES) != 0) return 0;
    for (int i = 0; i < PING_ADDRESS_COUNT; i++) {
        if (ip4_addr_get_u32(ip_2_ip4(addr)) != ip4_addr_get_u32(ip_2_ip4(&s_pingTo[i]))) continue;
        int none = -1;
        s_pingFrom.compare_exchange_strong(none, i);
        pbuf_free(p);
        return 1;   // ours: eaten
    }
    return 0;
}

err_t pingSendInCore(struct tcpip_api_call_data* d) {   // lwIP's core lock held
    PingCall* c = static_cast<PingCall*>(static_cast<void*>(d));
    if (!s_pingPcb) {
        s_pingPcb = raw_new(IP_PROTOCOL_ICMP);
        if (!s_pingPcb) return c->err = ERR_MEM;
        raw_recv(s_pingPcb, pingArrived, nullptr);
    }
    uint8_t m[ICMP_HEADER_BYTES + PING_MARK_BYTES] = {};
    m[0] = ICMP_ECHO_REQUEST;
    m[4] = (uint8_t)(s_pingId >> 8); m[5] = (uint8_t)s_pingId;
    m[6] = (uint8_t)(s_pingSeq >> 8); m[7] = (uint8_t)s_pingSeq;
    memcpy(m + ICMP_HEADER_BYTES, s_pingMark, PING_MARK_BYTES);
    uint16_t sum = internetChecksum(m, sizeof m);
    m[2] = (uint8_t)(sum >> 8); m[3] = (uint8_t)sum;
    for (int i = 0; i < PING_ADDRESS_COUNT; i++) {
        struct pbuf* p = pbuf_alloc(PBUF_IP, (u16_t)sizeof m, PBUF_RAM);
        if (!p) { c->err = ERR_MEM; continue; }
        pbuf_take(p, m, (u16_t)sizeof m);
        err_t e = raw_sendto(s_pingPcb, p, &s_pingTo[i]);
        pbuf_free(p);
        if (e == ERR_OK) c->sent++; else c->err = e;
    }
    return c->err;
}

// ── One name question ─────────────────────────────────────────────────────────
std::atomic<uint32_t> s_nameGen{0};
std::atomic<uint8_t>  s_nameState{0};   // 0 waiting, 1 an address, 2 none, 3 from lwIP's memory, 4 not asked
std::atomic<int>      s_nameErr{0};
char                  s_nameAsked[64];   // written before the hand-over to lwIP's task (tcpip_callback orders it)

void nameFound(const char*, const ip_addr_t* ip, void* arg) {   // lwIP's task
    if ((uint32_t)(uintptr_t)arg != s_nameGen.load()) return;   // an older question's answer
    s_nameState = (ip && IP_IS_V4(ip)) ? 1 : 2;
}
void nameStartOnTcpip(void* arg) {   // lwIP's task
    ip_addr_t a;
#if LWIP_IPV4 && LWIP_IPV6
    err_t e = dns_gethostbyname_addrtype(s_nameAsked, &a, nameFound, arg, LWIP_DNS_ADDRTYPE_IPV4);
#else
    err_t e = dns_gethostbyname(s_nameAsked, &a, nameFound, arg);
#endif
    if (e == ERR_OK) s_nameState = 3;                                  // lwIP's memory: no question was asked
    else if (e != ERR_INPROGRESS) { s_nameErr = e; s_nameState = 4; }   // not asked (no name server, no room...)
}

// ── The backup name servers (2026-12-18) ──────────────────────────────────────
// As esp-lwip (ESP-IDF 5.5.5) keeps them: three slots. The network's DHCP fills the first one or two and a lease's
// start clears them; the third (DNS_FALLBACK_SERVER_INDEX) DHCP never writes. A lookup starts at the first set slot;
// a silent server is left after DNS_MAX_RETRIES (~7 s) for the next SET slot (ESP_DNS skips empty ones), but an
// error answer moves on only when the very next slot is set - so the second is filled too when the network gave
// only one. Read from the source (dns.c dns_check_entry / dns_recv, dhcp.c dhcp_handle_ack, esp_netif_lwip.c).
static_assert(DNS_MAX_SERVERS >= 3 && DNS_FALLBACK_SERVER_INDEX == 2, "lwIP keeps fewer name servers than the backups need");
const char* const BACKUP_SERVERS[] = BACKUP_NAME_SERVERS;
static_assert(sizeof BACKUP_SERVERS / sizeof BACKUP_SERVERS[0] == 2, "BACKUP_NAME_SERVERS: lwIP's second slot and its third");

ip_addr_t dottedAddress(const char* s) {   // Config.h's dotted addresses (fixed, four numbers each)
    unsigned a = 0, b = 0, c = 0, d = 0;
    sscanf(s, "%u.%u.%u.%u", &a, &b, &c, &d);
    ip_addr_t ip;
    IP_ADDR4(&ip, a, b, c, d);
    return ip;
}
void backupServersOnTcpip(void*) {   // lwIP's task: the slots are lwIP's, changed only there
    ip_addr_t third = dottedAddress(BACKUP_SERVERS[1]);
    dns_setserver(DNS_FALLBACK_SERVER_INDEX, &third);
    if (ip_addr_isany(dns_getserver(1))) {
        ip_addr_t second = dottedAddress(BACKUP_SERVERS[0]);
        dns_setserver(1, &second);
    }
}
}  // namespace

namespace NetProbe {

int pingAddressCount() { return PING_ADDRESS_COUNT; }
const char* pingAddress(int i) { return i >= 0 && i < PING_ADDRESS_COUNT ? PING_ADDRESSES[i] : ""; }

int pingRound(int64_t waitMs, int& err) {
    static bool parsed = false;
    if (!parsed) {
        for (int i = 0; i < PING_ADDRESS_COUNT; i++) {   // Config.h's dotted addresses (fixed, four numbers each)
            unsigned a = 0, b = 0, c = 0, d = 0;
            sscanf(PING_ADDRESSES[i], "%u.%u.%u.%u", &a, &b, &c, &d);
            IP_ADDR4(&s_pingTo[i], a, b, c, d);
        }
        parsed = true;
    }
    s_pingFrom = -1;
    s_pingId = (uint16_t)esp_random();
    s_pingSeq++;
    for (size_t i = 0; i < PING_MARK_BYTES; i += 4) { uint32_t r = esp_random(); memcpy(s_pingMark + i, &r, 4); }
    s_pingOpen = true;
    PingCall c;
    tcpip_api_call(pingSendInCore, &c.call);
    err = c.sent ? ERR_OK : c.err;
    if (c.sent) {
        const int64_t until = Uptime::ms() + waitMs;
        while (s_pingFrom.load() < 0 && Uptime::ms() < until) delay(TASK_POLL_MS);
    }
    s_pingOpen = false;   // a later reply isn't this round's
    return s_pingFrom.load();
}

Asked askName(const char* name, int64_t waitMs, int& err, int64_t& tookMs) {
    err = 0;
    const int64_t started = Uptime::ms();
    uint32_t g = s_nameGen.fetch_add(1) + 1;
    snprintf(s_nameAsked, sizeof s_nameAsked, "%s", name);
    s_nameState = 0;
    if (tcpip_callback(nameStartOnTcpip, (void*)(uintptr_t)g) != ERR_OK) { tookMs = 0; return Asked::NOT_ASKED; }
    const int64_t until = started + waitMs;
    while (s_nameState.load() == 0 && Uptime::ms() < until) delay(TASK_POLL_MS);
    uint8_t st = s_nameState.load();
    s_nameGen++;   // a late answer is dropped
    tookMs = Uptime::ms() - started;
    switch (st) {
        case 1: return Asked::ADDRESS;
        case 3: return Asked::FROM_MEMORY;
        case 4: err = s_nameErr.load(); return Asked::NOT_ASKED;
        default: return Asked::NONE;   // 2: the name service said none; 0: nothing within waitMs
    }
}

void addBackupNameServers() {
    err_t e = tcpip_callback(backupServersOnTcpip, nullptr);
    if (e != ERR_OK) DiagnosticLog::record("Net", Texts::logBackupNameServersNotSet, NetHealth::lwipErrName(e));
}

}  // namespace NetProbe
