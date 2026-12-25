#pragma once
// The full simulator's own pieces (jcclock only) - see sim/README.md.
#include <mutex>
#include <atomic>
#include <string>
#include <cstdint>
#include "sim_platform.h"

namespace Sim {
    // The clock's main loop runs under this lock (and the simulator's own control port, which reads the
    // clock's memory between passes). Web requests do NOT (2026-12-04, the user: "split the simulator's
    // locks to be like the clock"): on the clock the web server's task runs beside the main loop (core 0 /
    // core 1), kept apart only by the clock's own locks (Display/Events/NTP/WiFi), which really lock here.
    // Until then every request waited for the main loop's pass - and, the main loop taking this lock again
    // at once whenever it ran behind, a request could wait seconds with no slow step anywhere.
    std::recursive_mutex& clockLock();
    // The web server's one task (AsyncTCP's "async_tcp"): every request's handler, upload pieces and
    // answer filling run one at a time under this lock, as on the clock - one task, side by side with loop().
    std::recursive_mutex& webTaskLock();

    // Ports on the PC for the clock's two network sides (sim_clock_main.cpp
    // options): the home network (STA, the address the clock got there) and
    // its own access point (192.168.4.1).
    extern int homePort, apPort;
    // The work clock (sim/start_clock.py dev, option --work-clock; the user, 2026-12-12): the only clock on the
    // plain address (port 80), and its home side reachable from every device on the home network, as the real
    // clock is. Every other clock: the PC only, never port 80 (sim_clock_main.cpp refuses it).
    extern bool workClock;
    const int WORK_CLOCK_PORT = 80;
    void startWebListeners();          // sim_web.cpp

    // Wi-Fi (sim_wifi.cpp)
    bool staUp();                      // joined a network, with an address
    bool apUp();                       // its own access point is on
    std::string apSsid(), apPass();    // its name and password (sim/hotspot.py makes it a real Wi-Fi)
    std::string staIpString();
    void wifiPumpEvents();             // driver events to the clock's handler - main loop, before loop()
    bool wifiInternet();               // the joined network reaches the internet
    bool serviceBlocked(const std::string& what);   // the world's "blocked": "ntp", or a download's URL
    bool worldBlocks(const std::string& word);      // the world's "blocked" holds exactly this word ("dns", "outside_dns", "ping")
    // lwIP's name servers (sim_net.cpp, 2026-12-18): a lease's start - the network's own in the first slot, the
    // second cleared, the third kept (as esp-lwip's DHCP); a lookup by name now - true = a server answers, after
    // tookMs (each silent server before it: lwIP's ~7 s), false = none does (tookMs: until lwIP gave up).
    void dhcpGaveNameServer();
    bool urlHostIsName(const std::string& url);   // a name, not a dotted address: it needs a name lookup
    bool nameServersAnswer(uint64_t& tookMs);
    bool fakeAnswer(const std::string& url, std::string& body);   // fake keywords: sets body for the fake answer
    int  fakeStatus(const std::string& url);                      // "retry429:": 429, else 200
    bool fakeHdr(const std::string& url, const std::string& name, std::string& value);  // "ratelimit:"/"retry429:": fake headers
    void loadWorld(const std::string& path);
    std::string worldJson();
    bool setWorldJson(const std::string& json, std::string& err);
    // A time server on this PC for the tests (sim/ntp_drill.py): packets to 127.x.x.x port 123
    // go to this port instead (0 = none; real time servers are never on 127.x). Its value at the start: the environment's
    // JC_NTP_LOCAL_PORT (sim_net.cpp - so no question can leave before it is known); changed while running: control /ntp-port.
    extern std::atomic<int> localNtpPort;

    // Where the simulated clock's non-LittleFS state lives: firmware slots,
    // RTC memory, the world (<state>/...). Next to the LittleFS folder.
    extern std::string stateDir;
    extern std::string firmwareVersion;   // the version this program plays (its slot's)
}
