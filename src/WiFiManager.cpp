#include "WiFiManager.h"
#include "Uptime.h"
#include "WiFiLock.h"
#include "Problems.h"
#include "Config.h"
#include "Calendar.h"
#include "StringTools.h"
#include "Storage.h"
#include "UpdateMail.h"
#include "NetProbe.h"

#include <ESPmDNS.h>
#include <LittleFS.h>
#include <ArduinoJson.h>
#include "WebUI.h" // Include WebUI.h to access WebUI::sendJson
#include "GeolocationService.h"
#include "DiagnosticLog.h"
#include "LogLevel.h"
#include "Tunables.h"
#include "Texts.h"
#include "Restart.h"
#include <cstring>
#include <atomic>
#include <mutex>
#include <algorithm>
#include <vector>
#include <esp_wifi.h>
#include <esp_system.h>

// === TUNABLES ===  (rule: see Config.h header)
static const IPAddress OWN_NETWORK_ADDRESS(192, 168, 4, 1);   // the clock's own Wi-Fi: its address (also the gateway)
static const int     HOSTNAME_LIMIT_CHARACTERS = 32;   // a host name is cut to this long
static const int64_t RESTART_DELAY_MS = 2000;          // a restart asked for waits this long
static const int     SCAN_RESULTS_LOGGED_COUNT = 5;    // how many networks of a scan are written to the log
static const int     BSSID_TAIL_CHARACTERS_COUNT = 5;  // an access point is named in the log by its last this many characters
static const int64_t      WIFI_CONNECT_TIMEOUT_MS = 10000; // Per STA attempt, before retrying
static const int           MAX_STA_RETRIES = 2;             // Allow 3 total attempts (0, 1, 2), then AP portal
static const int           SETUP_REDIRECT_AFTER_SECONDS = 10;   // the setup page sends the browser on to the clock's address after this
static const int64_t      WIFI_LINK_TO_IP_MS = 8000;      // after a link comes up, this long for the IP before retrying

// Switching to a stronger access point while connected (mesh / extender) -
// see serviceRoaming(). Connecting always picks the strongest one already
// (connectSTA()); this covers the signal fading later, e.g. a node switched off.
static const int           ROAM_WEAK_RSSI_DBM   = -78;                   // weaker than this counts as weak
static const int64_t      ROAM_WEAK_FOR_MS     = 30UL * 1000UL;          // weak this long before a scan
static const int64_t      ROAM_MIN_INTERVAL_MS = 10UL * 60UL * 1000UL;   // at most one scan per
static const int           ROAM_MIN_GAIN_DB     = 8;                      // switch only for at least this much better
static const int64_t      ROAM_SAMPLE_MS       = 5000;
TUNABLE_SHARED(ROAM_WEAK_RSSI_DBM) TUNABLE_SHARED(ROAM_WEAK_FOR_MS) TUNABLE_SHARED(ROAM_MIN_GAIN_DB) TUNABLE_SHARED(ROAM_SAMPLE_MS)
// "Weak this long" is read from samples: at least one sample must fall inside it
static_assert(ROAM_WEAK_FOR_MS > ROAM_SAMPLE_MS, "weak-for must span at least one signal sample");
// Not lower: the core gives an async scan 20 x this in total before calling
// it failed (WiFiScan.cpp), and while connected - with the clock's own AP up
// too - the radio keeps returning to its home channel between channels. At
// 120 ms every scan "failed" (2.4 s deadline); 300 ms = 6 s (2026-10-17).
static const uint32_t      ROAM_SCAN_MS_PER_CH  = 300;
// Several known networks, and the last connected one failed: the quick scan
// that picks the strongest other one (servicePickScan()). 100 ms per channel,
// ~1.3 s for all 13 - a network not heard that fast is too weak to matter.
// After PICK_SCAN_GIVE_UP_MS without a result, join in the saved order.
static const uint32_t      PICK_SCAN_MS_PER_CH  = 100;
static const int64_t      PICK_SCAN_GIVE_UP_MS = 6000;
// In setup mode with known networks (none could be joined): try them again this often.
static const int64_t      PORTAL_RETRY_MS = 2UL * 60UL * 1000UL;
TUNABLE_SHARED(PORTAL_RETRY_MS)
// The settings page's list of networks around (serviceListScan()): per
// channel like ROAM_SCAN_MS_PER_CH (connected, AP up - same reason), a list
// this young is handed out again instead of scanning anew, and a scan with no
// result by LIST_SCAN_GIVE_UP_MS counts as failed (an empty list).
static const uint32_t      LIST_SCAN_MS_PER_CH  = 300;
static const int64_t      LIST_FRESH_MS        = 30UL * 1000UL;
static const int64_t      LIST_SCAN_GIVE_UP_MS = 15000;
// Two clocks may not share a name (the user, 2026-11-28): the name is their own Wi-Fi's. Checked against
// the networks heard (that list's scan) when it is changed, and routinely: this long after the start,
// then every NAME_CHECK_EVERY_MS - only on a home network (in setup mode a scan would cut the phone off).
static const int64_t      NAME_CHECK_FIRST_MS  = 3LL * 60 * 1000;
static const int64_t      NAME_CHECK_EVERY_MS  = 24LL * 3600 * 1000;
static const int64_t      NAME_LIST_FRESH_MS   = 10LL * 60 * 1000;   // a new name: checked against a list this young
static const int64_t      NAME_CHECK_ASK_AGAIN_MS = 2000;   // its scan running: the page asks again after this (Retry-After)
TUNABLE_SHARED(NAME_CHECK_FIRST_MS)

// ─── State Machine Globals ──────────────────────────────────────────────────

static WiFiState       g_state = WiFiState::IDLE;
// Written by the Wi-Fi event handler, read by loop(): atomic, so the handler
// needs no lock - see WiFiEventHandler().
static std::atomic<bool>    g_disconnectEventTriggered{false};
static std::atomic<bool>    g_gotIpEventTriggered{false};
static std::atomic<int64_t>  g_lastLinkUpMs{0};   // Uptime::ms() of the last "link established" (0 = none)
static int64_t         g_stateTimer = 0;
static int64_t         g_lastConnectAttemptMs = 0;
static int64_t         g_restartAt = 0;
static int             g_retryCount = 0;

static int64_t         g_roamWeakSinceMs = 0;
static int64_t         g_roamLastScanMs = 0;
static int64_t         g_roamLastSampleMs = 0;
static bool            g_roamScanRunning = false;
static int64_t         g_roamScanStartedMs = 0;
static const int64_t      ROAM_SCAN_GIVE_UP_MS = 15000;   // a scan with no result by then counts as failed

// Which known network (0..WIFI_NETWORKS-1) is being joined / is joined; -1 =
// none yet. Which one to join: see connectSTA().
static int             g_joinSlot = -1;
static int             g_nextSlot = -1;            // join this one next: "Connect" on the page, or roaming's pick
// "Connect" pressed (web server task) - loop() takes it: its ask number << 8 | the slot, 0 = none
static std::atomic<uint64_t> g_connectRequest{0};
static std::atomic<uint32_t> g_connectAsks{0};     // asks numbered from 1 (requestConnect())
// The ask being carried out (main loop only): answered once the clock is on that network or its try failed
static uint32_t        g_connectAskInFlight = 0;
static int             g_connectAskSlot = -1;
// Its answer, read by the web task (connectResult()) - the page's "Connected to ..." or why not (2026-12-12)
static std::mutex      g_connectResultMutex;
static WiFiManager::ConnectResult g_connectResult;
static void answerConnect(uint32_t ask, bool ok, const char* why) {
    if (!ask) return;
    std::lock_guard<std::mutex> lock(g_connectResultMutex);
    if (ask <= g_connectResult.ask) return;
    g_connectResult.ask = ask;
    g_connectResult.ok = ok;
    g_connectResult.why = why;
}
// A try of the network asked for failed: why, in the page's words. The answer waits for where the clock ends
// up (connectAskSettled()) - with one known network the next try may be that network again and work.
static const char* g_connectAskWhy = nullptr;
// A reason that ends a join at once: the network refused the password, or isn't there
static bool joinRefused(uint8_t reason) {
    switch (reason) {
        case 2:   // AUTH_FAIL
        case 6:   // NOT_AUTHED
        case 15:  // 4WAY_HANDSHAKE_TIMEOUT (often a wrong password)
        case 201: // NO_AP_FOUND (not in range, or the name is wrong)
        case 202: // AUTH_FAIL (another code for it)
            return true;
        default: return false;
    }
}
// reason: the last one reported for THIS join (0 = none reported - it just didn't come up in time)
static void connectAskFailed(uint8_t reason) {
    if (!g_connectAskInFlight || g_joinSlot != g_connectAskSlot) return;
    g_connectAskWhy = reason == 201 ? Texts::answerWifiNetworkNotFound
                    : joinRefused(reason) ? Texts::answerWifiPasswordRefused : Texts::answerWifiNoAnswerInTime;
}
// The clock is on a network, or gave up on all of them: the ask is answered - joined, or the last reason its network failed
static void connectAskSettled(bool connected) {
    if (!g_connectAskInFlight) return;
    const bool ok = connected && g_joinSlot == g_connectAskSlot;
    answerConnect(g_connectAskInFlight, ok, ok ? "" : g_connectAskWhy ? g_connectAskWhy : Texts::answerWifiNoAnswerInTime);
    g_connectAskInFlight = 0;
    g_connectAskWhy = nullptr;
}
static bool            g_pickScanRunning = false;
static int64_t         g_pickScanStartedMs = 0;

// The settings page's list (heardNetworks() / serviceListScan()). The request
// comes from the web server task; the rest is under WiFiLock.
static std::atomic<bool> g_listRequest{false};
static bool            g_listScanRunning = false;
static int64_t         g_listScanStartedMs = 0;
static std::vector<WiFiManager::HeardNetwork> g_heard;
static int64_t         g_heardAtMs = 0;            // when g_heard was made (0 = never)
// Whether that scan worked: an empty list from a failed scan is "nothing heard", not "nobody there"
// (2026-12-13, the proxy audit: the name check said "free" when the scan had failed)
static bool            g_heardOk = false;
// Another network heard with this clock's name: its name, "" = none (Settings: Problems.h "name")
static std::mutex      g_twinLock;
static String          g_twinName;
static Timer           g_nameCheck;
static int64_t         g_nameCheckWait = NAME_CHECK_FIRST_MS;

// 2026-10-08: tried deferring the very first WiFi.begin() by 1.5s, on the
// theory that reason=202 (AUTH_FAIL) - a well-documented ESP32 Arduino core
// quirk, not a bug here - might be a radio-settling timing issue. 5-boot
// sample: 3 clean, 2 still hit it (one twice). Inconclusive - didn't
// reliably fix it, so reverted. The existing retry logic (below) already
// recovers in one cycle regardless; this was purely about avoiding the
// extra logged cycle, not a functional problem.
// 2026-10-17: after switching to a full-channel scan that joins the STRONGEST
// access point (connectSTA()), three test boots in a row showed no 202 at
// all - it was most likely the far mesh node refusing the first attempt.

// ── Read-only diagnostic counters (networking-reliability investigation) ────
static std::atomic<uint32_t> g_diagDisconnectCount{0};   // written by the event handler, like the flags above
static uint32_t g_diagReconnectCount      = 0;
static uint32_t g_diagApRebuildCount      = 0;
static uint32_t g_diagLastReconnectChainMs = 0;

// ─── WiFi Event Handler ─────────────────────────────────────────────────────

// The last disconnect the event handler saw, for loop() to log (the handler itself never logs to flash).
struct DisconnectNote { uint8_t reason; char ssid[33]; int rssi; uint32_t count; };
static DisconnectNote g_disconnectNote = {};
static portMUX_TYPE g_disconnectNoteMux = portMUX_INITIALIZER_UNLOCKED;
// Which join a report belongs to - by what it is about, never by its age (2026-12-13, the user: a refusal
// 1.3 s into a join was taken for a leftover of leaving the old network, "older than 2 s" being the rule,
// and the page said "no answer in time" instead of "password refused"). Every disconnect report is numbered
// as it arrives and keeps the network it names; a join remembers the number it began at. A report is about
// the join under way only if it came after that join began AND names that network. Same for an address: it
// counts for the network the last link-up named. (Written by the event handler under the note's spinlock.)
struct DisconnectSeen { uint8_t reason; char ssid[33]; uint32_t seq; };
static DisconnectSeen g_disconnectSeen = {};
static char           g_linkSsid[33] = "";   // the network the last "link established" named
static uint32_t       g_joinStartSeq = 0;    // main loop only: the report number when this join began
static uint8_t        g_joinReason = 0;      // main loop only: the last reason reported for this join (0 = none)
static DisconnectSeen disconnectSeen() {
    portENTER_CRITICAL(&g_disconnectNoteMux);
    const DisconnectSeen d = g_disconnectSeen;
    portEXIT_CRITICAL(&g_disconnectNoteMux);
    return d;
}
static String linkSsid() {
    char s[33];
    portENTER_CRITICAL(&g_disconnectNoteMux);
    memcpy(s, g_linkSsid, sizeof(s));
    portEXIT_CRITICAL(&g_disconnectNoteMux);
    return String(s);
}
static void logDisconnectNote() {   // loop(), before WiFiLock
    DisconnectNote n;
    portENTER_CRITICAL(&g_disconnectNoteMux);
    n = g_disconnectNote;
    g_disconnectNote.count = 0;
    portEXIT_CRITICAL(&g_disconnectNoteMux);
    if (!n.count) return;
    const char* name = WiFi.disconnectReasonName((wifi_err_reason_t)n.reason);
    DiagnosticLog::record("WIFI", Texts::logWifiDisconnectedWithReason, (int)n.reason, name && name[0] ? name : Texts::logUnknownInBrackets, n.ssid, n.rssi);
    if (n.count > 1) DiagnosticLog::record("WIFI", Texts::logWifiMoreDisconnectsBeforeThat, (unsigned)(n.count - 1));
}

void WiFiManager::WiFiEventHandler(WiFiEvent_t event, WiFiEventInfo_t info) {
    // No WiFiLock here (2026-10-18, core 3.x): loop() holds it while calling
    // WiFi.mode(), which in core 3.x waits until the Wi-Fi start event has
    // been through every handler - including this one. Taking the lock here
    // deadlocked the first connect: both CPUs idle until the 20 s watchdog
    // rebooted the clock. Everything written here is atomic instead.
    switch (event) {
        case ARDUINO_EVENT_WIFI_STA_DISCONNECTED:
            {
                uint8_t reason = info.wifi_sta_disconnected.reason;
                // Log only the basic reason to keep serial clean
                CLOCK_LOGF("WiFi", Texts::logWifiDisconnectedEvent, reason);
                
                g_disconnectEventTriggered = true;
                g_diagDisconnectCount++;
                // Its log line is written by loop() (logDisconnectNote()): record() can wait for a flash write,
                // and this handler must never wait (2026-12-11, a code review). A spinlock only, no lock.
                size_t n = info.wifi_sta_disconnected.ssid_len < 32 ? info.wifi_sta_disconnected.ssid_len : 32;
                portENTER_CRITICAL(&g_disconnectNoteMux);
                g_disconnectNote.reason = reason;
                memcpy(g_disconnectNote.ssid, info.wifi_sta_disconnected.ssid, n);
                g_disconnectNote.ssid[n] = '\0';
                g_disconnectNote.rssi = info.wifi_sta_disconnected.rssi;
                g_disconnectNote.count++;
                g_disconnectSeen.reason = reason;
                memcpy(g_disconnectSeen.ssid, g_disconnectNote.ssid, sizeof(g_disconnectSeen.ssid));
                g_disconnectSeen.seq++;
                portEXIT_CRITICAL(&g_disconnectNoteMux);
            }
            break;
        case ARDUINO_EVENT_WIFI_STA_GOT_IP:
            CLOCK_LOGF("WiFi", Texts::logEventGotIpAddress, IPAddress(info.got_ip.ip_info.ip.addr).toString().c_str());
            g_gotIpEventTriggered = true;
            break;
        case ARDUINO_EVENT_WIFI_STA_CONNECTED:
            g_lastLinkUpMs = Uptime::ms() | 1;   // never 0
            {
                size_t n = info.wifi_sta_connected.ssid_len < 32 ? info.wifi_sta_connected.ssid_len : 32;
                portENTER_CRITICAL(&g_disconnectNoteMux);
                memcpy(g_linkSsid, info.wifi_sta_connected.ssid, n);
                g_linkSsid[n] = '\0';
                portEXIT_CRITICAL(&g_disconnectNoteMux);
            }
            {
                // Link facts for diagnosing slow connects (2026-10-18, core 3.x):
                // power save should be off (setSleep(false)), transmit power max.
                wifi_ps_type_t ps = WIFI_PS_NONE;
                esp_wifi_get_ps(&ps);
                const uint8_t* b = info.wifi_sta_connected.bssid;
                CLOCK_LOGF("WiFi", Texts::logEventPhysicalLinkEstablished,
                          b[4], b[5], (int)info.wifi_sta_connected.channel, (int)WiFi.RSSI(), (int)ps, (int)WiFi.getTxPower());
            }
            break;
        default: break;
    }
}

// ─── Helpers ──────────────────────────────────────────────────────────────────

static const char* getWlStatusName(wl_status_t status) {
    switch (status) {
        case WL_IDLE_STATUS:     return Texts::logWifiStatusIdle;
        case WL_NO_SSID_AVAIL:   return Texts::logWifiStatusNoNetworkAvailable;
        case WL_SCAN_COMPLETED:  return Texts::logWifiStatusScanCompleted;
        case WL_CONNECTED:       return Texts::logWifiStatusConnected;
        case WL_CONNECT_FAILED:  return Texts::logWifiStatusConnectFailed;
        case WL_CONNECTION_LOST: return Texts::logWifiStatusConnectionLost;
        case WL_DISCONNECTED:    return Texts::logWifiStatusDisconnected;
        case WL_NO_SHIELD:       return Texts::logWifiStatusNoWifiHardware;
        default:                 return Texts::logWifiStatusUnknown;
    }
}

static String makeMdnsHost(const String& projectName) {
    return StringTools::makeMdnsHostname(projectName);
}

static DNSServer       dnsServer;
static AsyncWebServer* server = nullptr;
static bool            g_apActive = false;
// The AP that's up is the synchronized one (startAP()), not the setup one.
// Atomic: the web server's filters read it (ON_STA_OR_SYNCED_AP_FILTER).
static std::atomic<bool> g_syncedApUp{false};
// Last loop() pass that saw a working connection (offlineForMs()).
static int64_t         g_lastOnlineMs = 0;
static AppConfig*      g_cfgPtr = nullptr;
static String          g_mdnsHost = makeMdnsHost(PROJECT_NAME_DEFAULT);  // Hostname without .local suffix
static const char* portal_html = R"rawliteral(
<!DOCTYPE HTML><html>
<head><title>Jewish Clock Setup</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  body { font-family: sans-serif; text-align: center; padding: 16px; }
  select, input { width: 90%; padding: 10px; margin: 8px 0; border-radius: 5px; border: 1px solid #ccc; }
  button { padding: 10px 18px; margin: 8px 4px; border-radius: 5px; border: none; background: #007bff; color: white; cursor: pointer; }
  .row { display: flex; justify-content: center; align-items: center; }
  .row input { flex: 1 1 0; min-width: 0; width: auto; }
  .small { flex: 0 0 auto; width: auto; white-space: nowrap; }
</style>
</head>
<body>
  <h2><<PROJECT_NAME>> Setup</h2>
  <p>Select your network from the list; password is prefilled if remembered.</p>
  <label for="ssidList">Available SSIDs</label><br>
  <select id="ssidList" size="6"></select><br>

  <form id="wifiForm" action="/save" method="POST">
    <input id="ssidInput" name="ssid" type="text" placeholder="SSID" maxlength="<<SSID_MAX>>" required><br>
    <div class="row">
      <input id="passwordInput" name="password" type="password" placeholder="<<PASS_HINT>>" maxlength="<<PASS_MAX>>">
      <button id="togglePassword" type="button" class="small">Show</button>
    </div>
    <input id="mailInput" name="mail" type="email" placeholder="<<MAIL_HINT>>" maxlength="<<MAIL_MAX>>"><br>
    <button type="submit">Connect</button>
  </form>
  <p style="margin-top:24px"><a href="/restore">Restore from backup</a></p>

  <script>
    const ssidList = document.getElementById('ssidList');
    const ssidInput = document.getElementById('ssidInput');
    const passwordInput = document.getElementById('passwordInput');
    const togglePassword = document.getElementById('togglePassword');

    function savePasswordForSSID(ssid, password) {
      if (!ssid) return;
      localStorage.setItem('wifiPwd_' + ssid, password || '');
    }

    function getSavedPassword(ssid) {
      return localStorage.getItem('wifiPwd_' + ssid) || '';
    }

    function setScanResults(networks) {
      ssidList.innerHTML = '';
      networks.sort((a,b)=>b.rssi-a.rssi);
      networks.forEach(n => {
        const opt = document.createElement('option');
        opt.value = n.ssid;
        opt.textContent = `${n.ssid} (${n.rssi} dBm${n.secure?' locked':''})`;
        ssidList.append(opt);
      });
      if (networks.length > 0 && !ssidInput.value) {
        ssidList.selectedIndex = 0;
        selectSsidFromDropdown();
      }
    }

    function selectSsidFromDropdown() {
      const ssid = ssidList.value;
      if (!ssid) return;
      ssidInput.value = ssid;
      const pwd = getSavedPassword(ssid);
      if (pwd) passwordInput.value = pwd;
    }

    // The first answer is usually "scanning" with no networks (the clock
    // starts a scan then): ask again until the list is there - asked once,
    // the list stayed empty until a reload (found 2026-11-07, sim/web_ui.py).
    async function scanNetworks() {
      for (let i = 0; i < 20; i++) {
        try {
          const resp = await fetch('/wifi-scan');
          if (!resp.ok) throw new Error('scan failed');
          const data = await resp.json();
          if (data.status !== 'scanning') { setScanResults(data.networks || []); return; }
        } catch (e) {
          console.log('Scan error', e);
        }
        await new Promise(r => setTimeout(r, 1500));
      }
    }

    ssidList.addEventListener('change', selectSsidFromDropdown);

    togglePassword.addEventListener('click', () => {
      passwordInput.type = passwordInput.type === 'password' ? 'text' : 'password';
      togglePassword.textContent = passwordInput.type === 'password' ? 'Show' : 'Hide';
    });

    document.getElementById('wifiForm').addEventListener('submit', () => {
      savePasswordForSSID(ssidInput.value, passwordInput.value);
    });

    scanNetworks();
  </script>
</body></html>)rawliteral";

bool WiFiManager::hasValidCredentials(const AppConfig& cfg) {
    for (int i = 0; i < WIFI_NETWORKS; i++) if (wifiSsidAt(cfg, i)[0]) return true;
    return false;
}

static int knownNetworkCount(const AppConfig& cfg) {
    int n = 0;
    for (int i = 0; i < WIFI_NETWORKS; i++) if (wifiSsidAt(cfg, i)[0]) n++;
    return n;
}

static bool isKnownSsid(const AppConfig& cfg, const String& ssid) {
    for (int i = 0; i < WIFI_NETWORKS; i++) if (wifiSsidAt(cfg, i)[0] && ssid == wifiSsidAt(cfg, i)) return true;
    return false;
}

// Join known network `slot`. The driver scans all channels for that name and
// takes its strongest access point (see connectSTA()).
// A round of joining the known networks ended in setup mode (2026-12-02: these were live-only lines -
// on the clock only "disconnected reason=N" was left of "why did it go to its setup Wi-Fi"). A Streak:
// one line when it starts, one when the reason changes, one with the length when it joins again.
static DiagnosticLog::Streak g_joinStreak;
static void joinFailed(const char* how) {
    uint8_t r = g_joinReason;   // this join's last reason, not another network's
    const char* name = WiFi.disconnectReasonName((wifi_err_reason_t)r);
    char detail[200];   // the text, a reason's name and a 32-byte network name (2026-12-11: 120 could cut the name)
    snprintf(detail, sizeof detail, Texts::logWifiGaveUpAfterAttemptsSetupModeMeanwhile,
             how, g_retryCount + 1, (int)r, name && name[0] ? name : "(unknown)",
             g_joinSlot >= 0 && g_cfgPtr ? wifiSsidAt(*g_cfgPtr, g_joinSlot) : "?");
    g_joinStreak.fail("WIFI", Texts::logWifiJoiningKnownNetworksStreakName, detail);
}

static void beginSlot(AppConfig& cfg, int slot) {
    g_joinSlot = slot;
    g_joinStartSeq = disconnectSeen().seq;   // reports from here on can be about this join
    g_joinReason = 0;
    g_lastLinkUpMs = 0;   // a link-up of an earlier join doesn't hold this one's timeout back
    WiFi.setScanMethod(WIFI_ALL_CHANNEL_SCAN);
    WiFi.setSortMethod(WIFI_CONNECT_AP_BY_SIGNAL);
    WiFi.begin(wifiSsidAt(cfg, slot), wifiPasswordAt(cfg, slot));
    g_lastConnectAttemptMs = Uptime::ms();   // the connect timeout starts now, not at the scan
}

// The known networks in the order to try them: those in the `n` scan results,
// strongest first, then those not heard (out of range, or a hidden name).
// `heard` gets a short summary for the log.
static std::vector<int> rankKnownNetworks(const AppConfig& cfg, int n, String& heard) {
    struct Candidate { int slot; int rssi; };
    std::vector<Candidate> c;
    for (int s = 0; s < WIFI_NETWORKS; s++) {
        if (!wifiSsidAt(cfg, s)[0]) continue;
        int best = -1000;
        for (int k = 0; k < n; k++)
            if (WiFi.SSID(k) == wifiSsidAt(cfg, s) && WiFi.RSSI(k) > best) best = WiFi.RSSI(k);
        c.push_back({s, best});
        heard += String(wifiSsidAt(cfg, s)) + "=" + (best > -1000 ? String(best) : String(Texts::logNetworkNotHeard)) + " ";
    }
    std::stable_sort(c.begin(), c.end(), [](const Candidate& a, const Candidate& b) { return a.rssi > b.rssi; });
    std::vector<int> order;
    for (const auto& x : c) order.push_back(x.slot);
    return order;
}

// The scan connectSTA() started is done (or taking too long): join the
// strongest known network - but not the one that just failed, if there is
// another (e.g. a network whose password changed must not block the rest).
void WiFiManager::servicePickScan() {
    int n = WiFi.scanComplete();
    if (n == WIFI_SCAN_RUNNING && Uptime::ms() - g_pickScanStartedMs < PICK_SCAN_GIVE_UP_MS) return;
    if (n == WIFI_SCAN_RUNNING) esp_wifi_scan_stop();
    g_pickScanRunning = false;
    String heard;
    std::vector<int> order = rankKnownNetworks(*g_cfgPtr, n > 0 ? n : 0, heard);
    WiFi.scanDelete();
    if (order.empty()) return;
    int slot = order[0];
    if (g_retryCount > 0 && order.size() > 1 && slot == g_joinSlot) slot = order[1];
    DiagnosticLog::record("WIFI", Texts::logJoiningNetworkAttemptWithScanDetails, wifiSsidAt(*g_cfgPtr, slot),
                          g_retryCount + 1, n, heard.c_str());
    beginSlot(*g_cfgPtr, slot);
}

uint32_t WiFiManager::requestConnect(int slot) {
    const uint32_t ask = ++g_connectAsks;
    g_connectRequest = ((uint64_t)ask << 8) | (uint8_t)slot;
    return ask;
}

WiFiManager::ConnectResult WiFiManager::connectResult() {
    std::lock_guard<std::mutex> lock(g_connectResultMutex);
    return g_connectResult;
}

int WiFiManager::connectedSlot() {
    WiFiLock::Guard guard;
    return (g_state == WiFiState::STA_CONNECTED && WiFi.status() == WL_CONNECTED) ? g_joinSlot : -1;
}

String WiFiManager::joiningSsid() {
    WiFiLock::Guard guard;
    if (g_pickScanRunning || g_joinSlot < 0 || !g_cfgPtr) return "";
    return wifiSsidAt(*g_cfgPtr, g_joinSlot);
}

/**
 * Central State Controller
 * Handles all side-effects when switching modes
 */
void WiFiManager::setState(WiFiState newState) {
    // setState() deliberately doesn't take WiFiLock itself (see WiFiLock.h) -
    // every caller is expected to already be inside a Guard. Verify that
    // instead of just trusting it, so a future call site added outside a
    // locked block doesn't silently reintroduce the race this lock exists
    // to fix - loudly, not by crashing a device nobody's watching live.
    if (!WiFiLock::heldByCurrentTask()) {
        LOG_AT(LogLevel::ERROR, "WiFi", Texts::logSetStateCalledWithoutWifiLock, (int)newState);
    }

    if (newState == g_state && newState != WiFiState::STA_CONNECTING) return;
    
    WiFiState oldState = g_state;
    g_state = newState;
    CLOCK_LOGF("WiFi", Texts::logTransitioningWifiState, (int)oldState, (int)newState);
    g_stateTimer = Uptime::ms();

    switch (newState) {
        case WiFiState::STA_CONNECTING:
            // NOTE: this used to call stopAP() here whenever coming from
            // STA_CONNECTED ("to ensure a clean, STA-only reconnection
            // attempt"), tearing the synchronized AP down on every single
            // reconnect - including a brief blip, not just a genuine outage -
            // and then paying the full startAP()+WebUI::startServer() cost
            // again once STA came back. ESP32 supports attempting an STA
            // reconnect while staying in WIFI_AP_STA the whole time (the
            // interfaces are independent netifs), so the AP is left running
            // through the reconnect attempt below instead. Bench-tested via
            // the temporary /api/debug/force-disconnect endpoint on
            // 2026-10-01: confirmed the AP survives (apRebuilds does not
            // increment) and STA still reconnects normally. If this is ever
            // reverted, connectSTA()'s WiFi.mode(WIFI_STA) call below is the
            // other half of the old "drop to pure STA to reconnect" pattern.
            g_lastConnectAttemptMs = Uptime::ms();
            CLOCK_LOGF("WiFi", Texts::logStateStaConnecting, (long long)Uptime::ms());
            connectSTA(*g_cfgPtr);
            break;

        case WiFiState::STA_CONNECTED:
            g_retryCount = 0; // Reset counter on successful connection
            g_diagReconnectCount++;
            g_joinStreak.ok("WIFI", Texts::logWifiJoiningKnownNetworksStreakName);
            connectAskSettled(true);   // "Connect" on the page: on that network, or why not
            // The network to try first next time (connectSTA()). Saved only
            // when it changes - normally never, so no flash writes per reconnect.
            if (g_joinSlot >= 0 && g_cfgPtr->wifiLastNetwork != g_joinSlot) {
                { SettingsLock::Guard g; g_cfgPtr->wifiLastNetwork = (int8_t)g_joinSlot; }
                Storage::saveConfigSoon();
            }
            CLOCK_LOGF("WiFi", Texts::logStateStaConnected, WiFi.localIP().toString().c_str());
            // Which access point (BSSID) and channel: tells mesh nodes apart.
            DiagnosticLog::record("WIFI", Texts::logWifiReconnected, (unsigned)g_diagReconnectCount, WiFi.RSSI(),
                                  WiFi.BSSIDstr().c_str(), (int)WiFi.channel(), WiFi.localIP().toString().c_str());
            g_mdnsHost = makeMdnsHost(g_cfgPtr->projectName);
            {
                // Set the hostname *after* getting an IP address. This is more reliable.
                String validHostname = StringTools::makeMdnsHostname(g_cfgPtr->projectName);
                validHostname.toLowerCase();
                if (validHostname.length() > HOSTNAME_LIMIT_CHARACTERS) {
                    validHostname = validHostname.substring(0, HOSTNAME_LIMIT_CHARACTERS);
                }
                WiFi.setHostname(validHostname.c_str());
            }
            // Geolocation is intentionally NOT synced here. It used to run on
            // every single STA (re)connection - including a transient signal
            // blip and recovery, not just first boot - which stacked an
            // ungated, up-to-5-second blocking HTTP call (plus a flash write
            // on success) onto the hot reconnect path. Investigation on
            // 2026-09-30 traced repeated, expensive reconnect-triggered work
            // like this to a device becoming progressively slower and
            // eventually fully unresponsive under poor signal (RSSI ~-88dBm),
            // because every blip re-ran the whole chain instead of just the
            // reconnect itself.
            // The place now follows the network (Location.cpp, from the main
            // loop): joining a network with a known place just activates it;
            // only a network without one gets a single lookup, in the
            // background.
            {
                int64_t __chainStartUs = Uptime::us();
                startAP(*g_cfgPtr); // Start the synchronized AP now that we are connected.
                g_diagLastReconnectChainMs = (uint32_t)((Uptime::us() - __chainStartUs) / 1000);
                CLOCK_LOGF("WiFi", Texts::logDiagReconnectChainTook,
                          (unsigned)g_diagReconnectCount, (unsigned)g_diagLastReconnectChainMs);
            }
            // startAP() above is a no-op after the first successful connection
            // (if (g_apActive) return) - so it can't be relied on to retry mDNS
            // on later reconnects. Call this directly, every time, instead; see
            // WebUI::scheduleMdnsRecheck()'s comment for why that retry matters.
            WebUI::scheduleMdnsRecheck(g_mdnsHost);
            break;

        case WiFiState::AP_PORTAL:
            CLOCK_LOGF("WiFi", Texts::logStateAccessPointPortalFallback);
            connectAskSettled(false);   // none joined: the network asked for failed, and why
            startAPPortal(*g_cfgPtr);
            break;

        case WiFiState::RESTART_PENDING:
            CLOCK_LOGF("WiFi", Texts::logStateRestartPending);
            g_restartAt = Uptime::ms() + RESTART_DELAY_MS;
            break;
            
        default: break;
    }
}

void WiFiManager::loop() {
    logDisconnectNote();
    WiFiLock::Guard guard;
    // 1. Handle planned reboots
    if (g_state == WiFiState::RESTART_PENDING && Uptime::ms() >= g_restartAt) {
        Restart::now(Texts::logRestartReasonSetupPageNetworkSaved);
        return;
    }

    // "Connect" pressed on the page for a known network: move there now.
    const uint64_t request = g_connectRequest.exchange(0);
    const int asked = request ? (int)(request & 0xFF) : -1;
    const uint32_t ask = (uint32_t)(request >> 8);
    if (asked >= 0) {
        if (asked >= WIFI_NETWORKS || !wifiSsidAt(*g_cfgPtr, asked)[0]) {   // removed since it was asked
            answerConnect(ask, false, Texts::answerNoSuchNetworkLowercase);
        } else if (g_state == WiFiState::AP_PORTAL) {
            answerConnect(ask, false, Texts::answerWifiInSetupMode);
        } else {
            DiagnosticLog::record("WIFI", Texts::logConnectPressedForNetwork, wifiSsidAt(*g_cfgPtr, asked));
            if (g_connectAskInFlight) answerConnect(g_connectAskInFlight, false, Texts::answerWifiConnectReplaced);
            g_connectAskWhy = nullptr;
            g_connectAskInFlight = ask;
            g_connectAskSlot = asked;
            g_nextSlot = asked;
            g_retryCount = 0;
            setState(WiFiState::STA_CONNECTING);
            return;
        }
    }

    const char* joining = g_joinSlot >= 0 ? wifiSsidAt(*g_cfgPtr, g_joinSlot) : "";
    if (g_gotIpEventTriggered) {
        g_gotIpEventTriggered = false;
        NetProbe::addBackupNameServers();   // the lease's start cleared the network's name-server slots: backups again
        // An address for the network the last link-up named: one left from before a join of another network
        // began (Connect pressed as the old one renewed its address) is not this join's success.
        const String on = linkSsid();
        if (g_state == WiFiState::STA_CONNECTING && on.length() && on != joining) {
            CLOCK_LOGF("WiFi", Texts::logWifiAddressForAnotherNetworkIgnored, on.c_str(), joining);
        } else {
            setState(WiFiState::STA_CONNECTED);
            return; // Return immediately to process the new state in the next loop
        }
    }

    // 2. Handle Asynchronous Disconnect Events
    if (g_disconnectEventTriggered) {
        g_disconnectEventTriggered = false;
        const DisconnectSeen d = disconnectSeen();
        // About the network joined or being joined, and from after this join began (see DisconnectSeen). A
        // report naming no network is taken by its number alone - the chip names one in every report seen so far.
        const bool aboutThisJoin = d.seq > g_joinStartSeq && (!d.ssid[0] || strcmp(d.ssid, joining) == 0);

        if (g_state == WiFiState::STA_CONNECTING && g_pickScanRunning) {
            // Still choosing a network - nothing joined yet, so this is a
            // leftover from the previous connection.
        } else if (!aboutThisJoin) {
            // Leaving the old network (or a report from before this join began): not this join's answer
            CLOCK_LOGF("WiFi", Texts::logWifiReportNotAboutThisJoin, (int)d.reason, d.ssid, joining);
        } else if (g_state == WiFiState::STA_CONNECTING) {
            // This join's answer: a refusal ends it at once, the page told why
            g_joinReason = d.reason;
            if (joinRefused(d.reason)) {
                CLOCK_LOGF("WiFi", Texts::logDisconnectReasonFatal, (int)d.reason);
                connectAskFailed(d.reason);
                if (g_retryCount < MAX_STA_RETRIES) {
                    g_retryCount++; // This will be attempt #2 or #3
                    CLOCK_LOGF("WiFi", Texts::logConnectionAttemptFailedRetrying, g_retryCount, (int)d.reason);
                    setState(WiFiState::STA_CONNECTING); // Immediate retry
                } else {
                    CLOCK_LOGF("WiFi", Texts::logFatalErrorAfterRetriesTriggeringSetupMode, (int)d.reason, g_retryCount);
                    joinFailed("refused");
                    g_retryCount = 0;
                    setState(WiFiState::AP_PORTAL);
                }
                return;
            }
            CLOCK_LOGF("WiFi", Texts::logDisconnectReasonRecoverable, (int)d.reason);
        } else if (g_state == WiFiState::STA_CONNECTED) {
            // We were connected but lost it. Re-enter connecting state to show status.
            CLOCK_LOGF("WiFi", Texts::logConnectionLostAttemptingToReconnect);
            setState(WiFiState::STA_CONNECTING);
        }
    }

    // 3. State-specific timeouts and health checks
    switch (g_state) {
        case WiFiState::STA_CONNECTING:
            if (g_pickScanRunning) { servicePickScan(); break; }
            // Use a dedicated timer for connection attempts. It restarts when
            // a link comes up: the IP address follows a few seconds later,
            // and restarting the connection right then threw away a link the
            // core had just re-established on its own (2026-10-18, core 3.x:
            // ~4 s longer to get online after a restart).
            if (Uptime::ms() - g_lastConnectAttemptMs > WIFI_CONNECT_TIMEOUT_MS &&
                (g_lastLinkUpMs == 0 || Uptime::ms() - g_lastLinkUpMs > WIFI_LINK_TO_IP_MS)) {
                connectAskFailed(g_joinReason);
                if (g_retryCount < MAX_STA_RETRIES) {
                    g_retryCount++; // This will be attempt #2 or #3
                    CLOCK_LOGF("WiFi", Texts::logConnectionTimedOutRetrying, g_retryCount);
                    setState(WiFiState::STA_CONNECTING);
                } else {
                    CLOCK_LOGF("WiFi", Texts::logWifiConnectionTimedOutRevertingToOwnWifi);
                    joinFailed(Texts::logTimedOut);
                    g_retryCount = 0;
                    setState(WiFiState::AP_PORTAL);
                }
            }
            break;

        case WiFiState::AP_PORTAL:
            // Known networks, but none could be joined (e.g. the router still
            // starting after a power cut, or the network last used gone): keep
            // trying them, the usual way, every PORTAL_RETRY_MS - the setup
            // hotspot stays up meanwhile. Before 2026-10-21 only the core's own
            // auto-reconnect (one network) ever got the clock out of here.
            if (hasValidCredentials(*g_cfgPtr) && Uptime::ms() - g_stateTimer >= PORTAL_RETRY_MS) {
                DiagnosticLog::record("WIFI", Texts::logSetupModeTryingKnownNetworksAgain);
                g_retryCount = 0;
                setState(WiFiState::STA_CONNECTING);
            }
            break;

        case WiFiState::STA_CONNECTED:
            // Verify we still have a valid IP (some routers de-auth silently)
            if (WiFi.status() != WL_CONNECTED || WiFi.localIP() == IPAddress(0,0,0,0)) {
                CLOCK_LOGF("WiFi", Texts::logWifiIpLostWhileConnected);
                DiagnosticLog::record("WIFI", Texts::logConnectionGoneWithoutAWordJoiningAgain,
                                      (int)WiFi.status(), WiFi.localIP().toString().c_str());
                setState(WiFiState::STA_CONNECTING);
            } else {
                g_lastOnlineMs = Uptime::ms();
                serviceRoaming();
            }
            break;

        default: break;
    }
    if (!g_nameCheck.running()) g_nameCheck.start();
    if (g_state == WiFiState::STA_CONNECTED && g_nameCheck.passed(g_nameCheckWait)) {   // the routine name check
        g_nameCheck.start();
        g_nameCheckWait = NAME_CHECK_EVERY_MS;
        if (!g_listScanRunning) g_listRequest = true;
    }
    serviceListScan();

    if (g_apActive) {
        dnsServer.processNextRequest();
    }

    // 4. Log status changes
    static wl_status_t lastStatus = WL_IDLE_STATUS;
    wl_status_t currentStatus = WiFi.status();
    if (currentStatus != lastStatus) {
        CLOCK_LOGF("WiFi", Texts::logPhysicalStatus, getWlStatusName(currentStatus));
        lastStatus = currentStatus;
    }
}

/**
 * While connected: if the signal stays weak, look for a clearly stronger
 * access point of any known network and move to it. Runs with WiFiLock held
 * (from loop()). The scan runs in the background (async), so loop() never
 * waits for it. Moving = the normal reconnect path (setState(STA_CONNECTING)),
 * which joins the strongest access point anyway - the scan only decides
 * whether a reconnect is worth it. The display never depends on Wi-Fi; a
 * move costs the clock 1-3 s of network, invisible on the screen.
 */
void WiFiManager::serviceRoaming() {
    int64_t now = Uptime::ms();
    if (g_roamScanRunning) {
        int n = WiFi.scanComplete();
        if (n == WIFI_SCAN_RUNNING && now - g_roamScanStartedMs < ROAM_SCAN_GIVE_UP_MS) return;
        g_roamScanRunning = false;
        if (n < 0) {
            DiagnosticLog::record("WIFI", Texts::logWifiRoamScanFailed, n == WIFI_SCAN_RUNNING ? Texts::logNoResultWithinFifteenSeconds : "failed", n);
            WiFi.scanDelete();
            return;
        }
        int curRssi = WiFi.RSSI();
        String curBssid = WiFi.BSSIDstr();
        int bestRssi = -127, shown = 0;
        String bestBssid, bestSsid, seen;
        for (int i = 0; i < n; i++) {
            if (!isKnownSsid(*g_cfgPtr, WiFi.SSID(i))) continue;   // any known network, not only the current one
            String b = WiFi.BSSIDstr(i);
            int r = WiFi.RSSI(i);
            // Short form for the log line: last two bytes of the address.
            if (shown++ < SCAN_RESULTS_LOGGED_COUNT) seen += b.substring(b.length() - BSSID_TAIL_CHARACTERS_COUNT) + "/ch" + String(WiFi.channel(i)) + "/" + String(r) + " ";
            if (b != curBssid && r > bestRssi) { bestRssi = r; bestBssid = b; bestSsid = WiFi.SSID(i); }
        }
        WiFi.scanDelete();
        bool better = bestBssid.length() && bestRssi >= curRssi + ROAM_MIN_GAIN_DB;
        DiagnosticLog::record("WIFI", Texts::logWifiRoamScanResult,
                              curBssid.substring(curBssid.length() - BSSID_TAIL_CHARACTERS_COUNT).c_str(), curRssi, seen.c_str(),
                              better ? "switching" : "staying");
        if (better) {
            g_roamWeakSinceMs = 0;
            // Exactly that network next (connectSTA() would otherwise go back
            // to the last connected one first); the driver then joins its
            // strongest access point.
            for (int s = 0; s < WIFI_NETWORKS; s++) if (bestSsid == wifiSsidAt(*g_cfgPtr, s)) g_nextSlot = s;
            setState(WiFiState::STA_CONNECTING);
        }
        return;
    }
    if (g_listScanRunning) return;   // one scan at a time: they share the results
    if (now - g_roamLastSampleMs < ROAM_SAMPLE_MS) return;
    g_roamLastSampleMs = now;
    int rssi = WiFi.RSSI();
    if (rssi == 0 || rssi >= ROAM_WEAK_RSSI_DBM) { g_roamWeakSinceMs = 0; return; }
    if (!g_roamWeakSinceMs) { g_roamWeakSinceMs = now ? now : 1; return; }
    if (now - g_roamWeakSinceMs < ROAM_WEAK_FOR_MS) return;
    if (g_roamLastScanMs && now - g_roamLastScanMs < ROAM_MIN_INTERVAL_MS) return;
    g_roamLastScanMs = now ? now : 1;
    // Our own network's name only, unless more are known: then all names
    // (a scan can only filter by one), and the known ones are picked out above.
    const char* only = knownNetworkCount(*g_cfgPtr) > 1 ? nullptr : wifiSsidAt(*g_cfgPtr, g_joinSlot >= 0 ? g_joinSlot : 0);
    int16_t started = WiFi.scanNetworks(true /*async*/, false, false, ROAM_SCAN_MS_PER_CH, 0, only);
    if (started == WIFI_SCAN_FAILED) {
        DiagnosticLog::record("WIFI", Texts::logRoamScanCouldNotStart, rssi);
        return;
    }
    g_roamScanStartedMs = now;
    g_roamScanRunning = true;
}

String WiFiManager::nameProblem(const String& name, int& retryS, bool rescan) {
    retryS = 0;
    {
        WiFiLock::Guard guard;
        // a scan only on a home network or in setup mode (a restore onto a new clock); while connecting
        // none: "free" now, the routine check follows
        if (g_state != WiFiState::STA_CONNECTED && g_state != WiFiState::AP_PORTAL) return String();
    }
    WiFiLock::Guard guard;
    if (rescan) g_heardAtMs = 0;   // the next list (a running scan counts)
    if (!g_heardAtMs || Uptime::ms() - g_heardAtMs >= NAME_LIST_FRESH_MS) {   // none young enough: one now, asked again
        if (!g_listScanRunning) g_listRequest = true;
        retryS = (int)(NAME_CHECK_ASK_AGAIN_MS / 1000);
        return Texts::answerClockNameCheckingAvailable;
    }
    if (!g_heardOk) {   // the last scan failed: could not check - another asked for, the person tries again
        if (!g_listScanRunning) g_listRequest = true;
        return Texts::answerClockNameCouldNotCheck;
    }
    for (const HeardNetwork& h : g_heard)
        if (h.ssid.equalsIgnoreCase(name)) return Texts::fill(Texts::answerClockNameTakenNotSaved, h.ssid);
    return String();
}


bool WiFiManager::heardNetworks(std::vector<HeardNetwork>& out, bool rescan) {
    WiFiLock::Guard guard;
    if (rescan) g_heardAtMs = 0;   // wait for the next result (a running scan counts)
    if (g_heardAtMs && Uptime::ms() - g_heardAtMs < LIST_FRESH_MS) {
        out = g_heard;
        return true;
    }
    // Not while one runs: the page asks every second, and each ask started
    // the next scan right after the last - it never saw a result (2026-11-03).
    if (!g_listScanRunning) g_listRequest = true;
    return false;
}

// Runs with WiFiLock held (from loop()). A scan the page asked for starts
// only while connected and no scan of the clock's own runs (they share the
// one result list); until then the request waits. While connecting, the
// radio is busy - connectSTA() cancels a running one.
void WiFiManager::serviceListScan() {
    if (g_listScanRunning) {
        int n = WiFi.scanComplete();
        if (n == WIFI_SCAN_RUNNING && Uptime::ms() - g_listScanStartedMs < LIST_SCAN_GIVE_UP_MS) return;
        if (n == WIFI_SCAN_RUNNING) esp_wifi_scan_stop();
        g_listScanRunning = false;
        g_heard.clear();
        for (int i = 0; i < n; i++) {
            String ssid = WiFi.SSID(i);
            if (!ssid.length()) continue;   // hidden network
            bool secure = WiFi.encryptionType(i) != WIFI_AUTH_OPEN;
            auto same = std::find_if(g_heard.begin(), g_heard.end(), [&](const HeardNetwork& h) { return h.ssid == ssid; });
            if (same == g_heard.end()) g_heard.push_back({ ssid, WiFi.RSSI(i), secure });
            else if (WiFi.RSSI(i) > same->rssi) same->rssi = WiFi.RSSI(i);
        }
        std::sort(g_heard.begin(), g_heard.end(), [](const HeardNetwork& a, const HeardNetwork& b) { return a.rssi > b.rssi; });
        // Another network with this clock's name, in any letter case? The clock never hears its own Wi-Fi in
        // its own scans (the real clock's, 2026-11-20: two scans with its Wi-Fi up, neither listed it) - no
        // exclusion here, it could only hide a real one (the user, 2026-11-28).
        if (n >= 0 && g_cfgPtr) {
            String twin;
            for (int i = 0; i < n && !twin.length(); i++)
                if (WiFi.SSID(i).equalsIgnoreCase(g_cfgPtr->projectName)) twin = WiFi.SSID(i);
            {
                std::lock_guard<std::mutex> g(g_twinLock);
                if (twin.length() && !g_twinName.length()) DiagnosticLog::record("WIFI", Texts::logNearbyWifiHasClocksName, twin.c_str());
                g_twinName = twin;
            }
            // Settings (Problems.h "name"): heard after none, or another network = a new occurrence. None now: the
            // clock renamed since (its reason names another name) = put right by the person at the page, seen by
            // them; the same name = that network went away by itself, listed until "OK, seen"
            if (twin.length()) Problems::present(Problems::Kind::Name, Texts::fill(Texts::answerClockNameSharedWithNearbyNetwork, twin));
            else if (Problems::reason(Problems::Kind::Name).equalsIgnoreCase(
                         Texts::fill(Texts::answerClockNameSharedWithNearbyNetwork, String(g_cfgPtr->projectName))))
                Problems::gone(Problems::Kind::Name);
            else Problems::forget(Problems::Kind::Name);
        }
        WiFi.scanDelete();
        g_heardAtMs = Uptime::ms() | 1;
        g_heardOk = n >= 0;
        if (n < 0) DiagnosticLog::record("WIFI", Texts::logNetworkListForPageScanResult, n == WIFI_SCAN_RUNNING ? Texts::logNetworkListScanGaveNoResult : "failed", n);
        else CLOCK_LOGF("WiFi", Texts::logNetworkListForPageNamesFound, (int)g_heard.size(), n);
        return;
    }
    // On a home network, or in setup mode when asked (the setup page scans there too - a restore's name check)
    if (!g_listRequest || (g_state != WiFiState::STA_CONNECTED && g_state != WiFiState::AP_PORTAL) || g_roamScanRunning || g_pickScanRunning) return;
    g_listRequest = false;
    if (WiFi.scanNetworks(true /*async*/, false, false, LIST_SCAN_MS_PER_CH) == WIFI_SCAN_FAILED) {
        DiagnosticLog::record("WIFI", Texts::logNetworkListForPageScanCouldNotStart);
        g_heard.clear();
        g_heardAtMs = Uptime::ms() | 1;
        g_heardOk = false;
        return;
    }
    g_listScanStartedMs = Uptime::ms();
    g_listScanRunning = true;
}

String WiFiManager::getStatusMessage() {
    WiFiLock::Guard guard;
    String info = "";
    switch(g_state) {
        // The "Connecting..." message is now handled by MessageAggregator
        // for better context (it can show the SSID name).
        case WiFiState::AP_PORTAL:
            // Only while the setup hotspot is what's up. Once the clock has
            // been online its own synchronized Wi-Fi stays up instead
            // (startAPPortal() doesn't replace it) with the full page - the
            // screen then keeps its slides plus "Internet unreachable"
            // (MessageAggregator, the user 2026-11-06); naming "...Setup"
            // there sent people to a network that didn't exist.
            // Scrolls, and starts over when read (MessageAggregator::loop()).
            if (!g_syncedApUp)
                info = Texts::fill(Texts::screenSetupJoinWifiAndOpenAddress, String(AP_SSID_PREFIX) + "Setup", apPassword());
            break;
        // In all other states (eg. connected, connecting), return an empty string
        // to avoid cluttering the display.
        default: info = ""; break;
    }
    return info;
}

bool WiFiManager::isApActive() {
    WiFiLock::Guard guard;
    return g_apActive;
}

bool WiFiManager::syncedApUp() { return g_syncedApUp; }

int64_t WiFiManager::offlineForMs() {
    WiFiLock::Guard guard;
    if (g_state == WiFiState::STA_CONNECTED && WiFi.status() == WL_CONNECTED) return 0;
    return Uptime::ms() - g_lastOnlineMs;
}

String WiFiManager::ownWifiName() {
    if (!g_syncedApUp && g_apActive) return String(AP_SSID_PREFIX) + "Setup";
    return g_cfgPtr ? String(g_cfgPtr->projectName).substring(0, WIFI_SSID_MAX_BYTES) : String();   // as startAP() names it
}

// The clock's own Wi-Fi password: the one in its settings, always (the user, 2026-11-14:
// every clock alike - made once, then fixed for that clock). None there yet (first start,
// factory reset, or settings from a version that used the compiled-in one): the
// compiled-in AP_PASSWORD_DEFAULT if this build has one - so a clock that had it keeps
// it - else a random one; either is written to the settings and stays.
const char* WiFiManager::apPassword() {
    if (!g_cfgPtr) return AP_PASSWORD_DEFAULT;
    // Asked by the main loop and by web requests (the page, the login check): the check and the making are one
    // step - two tasks made two different passwords, one shown, the other saved (2026-12-11, a code review).
    // Order: this lock, then the settings lock.
    static std::mutex s_makeLock;
    std::lock_guard<std::mutex> make(s_makeLock);
    char* pw = g_cfgPtr->apPassword;
    if (Storage::apPasswordProblem(pw).length()) {   // none yet - or one the radio would refuse
        if (pw[0]) DiagnosticLog::record("WIFI", Texts::logClocksOwnWifiPasswordInSettingsNotUsableNewOne,
                                         Storage::apPasswordProblem(pw).c_str());
        if (AP_PASSWORD_DEFAULT[0]) {
            { SettingsLock::Guard g; StringTools::utf8Copy(g_cfgPtr->apPassword, AP_PASSWORD_DEFAULT); }
            DiagnosticLog::record("WIFI", Texts::logClocksOwnWifiPasswordKeptInSettings);
        } else {
            char made[AP_OWN_PASSWORD_CHARS + 1];
            for (int i = 0; i < AP_OWN_PASSWORD_CHARS; i++)
                made[i] = AP_OWN_PASSWORD_LETTERS[esp_random() % (sizeof(AP_OWN_PASSWORD_LETTERS) - 1)];
            made[AP_OWN_PASSWORD_CHARS] = '\0';
            { SettingsLock::Guard g; StringTools::utf8Copy(g_cfgPtr->apPassword, made); }
            DiagnosticLog::record("WIFI", Texts::logClocksOwnWifiGotItsOwnPassword);
        }
        Storage::saveConfigSoon();
    }
    return pw;
}

// ─── Private Actions (Triggered by State Transitions) ───────────────────────

void WiFiManager::begin(AppConfig& cfg) {
    g_cfgPtr = &cfg;
    g_mdnsHost = makeMdnsHost(cfg.projectName);
    g_retryCount = 0; // Reset retries on fresh boot
    WiFi.persistent(false);
    WiFi.onEvent(WiFiEventHandler);

    // The event handler registered just above can already be running on the
    // WiFi event task, so this first transition needs the lock like any other
    // (setState() verifies it, and logged a violation on every boot without it).
    WiFiLock::Guard guard;
    if (hasValidCredentials(cfg)) {
        setState(WiFiState::STA_CONNECTING);
    } else {
        setState(WiFiState::AP_PORTAL);
    }
}

void WiFiManager::connectSTA(AppConfig& cfg) {
    // Off (2026-10-21): this state machine does every reconnect itself -
    // the last network first, then the others (connectSTA()), and from setup
    // mode every PORTAL_RETRY_MS. The core's own auto-reconnect kept retrying
    // just the one network every ~3 s in parallel, which kept the radio busy:
    // scans for the other networks failed or came back empty.
    WiFi.setAutoReconnect(false);

    // Only force pure STA mode when there's no AP running yet (first boot, or
    // falling back from AP_PORTAL). If the synchronized AP is already active,
    // this is a reconnect attempt - leave WiFi in WIFI_AP_STA. WiFi.begin()
    // reconnects the STA side of a combined AP_STA interface on its own;
    // forcing WIFI_STA here would silently drop the AP for the whole
    // reconnect attempt, same as the stopAP() call removed from setState()'s
    // STA_CONNECTING case above (the other half of this fix). Bench-tested
    // via /api/debug/force-disconnect and a real RF dip on 2026-10-01:
    // apRebuilds stays flat, STA still reconnects normally either way.
    if (!g_apActive) {
        WiFi.mode(WIFI_STA);
    }

    // Disable WiFi power save mode. This can improve stability and prevent DHCP issues.
    WiFi.setSleep(false);

    // For Arduino Core 2.x, explicitly set the minimum security to WPA2-PSK.
    // This can help with WPA2/WPA3 mixed-mode routers.
    CLOCK_LOGF("WiFi", Texts::logSettingMinimumSecurityToWpa2);
    WiFi.setMinSecurity(WIFI_AUTH_WPA2_PSK);

    // Join the STRONGEST access point with this network name, not the first
    // one found. The default "fast" scan stops at the first match (by channel
    // order), so with a mesh / router + extender the clock could latch onto a
    // far node: seen 2026-10-17, three restarts in a row at -90..-93 dBm
    // (web page unreachable for minutes) until a disconnect made it rejoin
    // at -64..-73. A full scan costs ~1-2 s per connect; sorting by signal is
    // already the default but only matters with a full scan. (beginSlot())
    if (g_roamScanRunning) { WiFi.scanDelete(); g_roamScanRunning = false; }
    if (g_listScanRunning) {   // the page gets "none heard"
        esp_wifi_scan_stop(); WiFi.scanDelete();
        g_listScanRunning = false; g_heard.clear(); g_heardAtMs = Uptime::ms() | 1; g_heardOk = false;
    }
    g_pickScanRunning = false;
    int known = knownNetworkCount(cfg);
    if (!known) return;
    // Which known network to join (the user, 2026-10-21: stay with the last
    // connected one while it works, even if another is stronger):
    // 1. One asked for - "Connect" on the page, or the clearly stronger
    //    one roaming found (serviceRoaming()).
    int asked = g_nextSlot;
    g_nextSlot = -1;
    if (asked >= 0 && asked < WIFI_NETWORKS && wifiSsidAt(cfg, asked)[0]) {
        DiagnosticLog::record("WIFI", Texts::logJoiningNetworkAskedFor, wifiSsidAt(cfg, asked));
        beginSlot(cfg, asked);
        return;
    }
    // 2. First try: the last connected one, straight away - no scan, no delay.
    int last = cfg.wifiLastNetwork;
    if (g_retryCount == 0 && last >= 0 && last < WIFI_NETWORKS && wifiSsidAt(cfg, last)[0]) {
        beginSlot(cfg, last);
        return;
    }
    // 3. Only one known: that one.
    if (known == 1) {
        for (int s = 0; s < WIFI_NETWORKS; s++) {
            if (wifiSsidAt(cfg, s)[0]) { beginSlot(cfg, s); return; }
        }
    }
    // 4. Otherwise (it failed, or none yet): a quick scan in the background,
    //    then the strongest known one - loop() picks it (servicePickScan()).
    // A scan can't start while the radio is still trying to connect (ESP-IDF
    // refuses it: ESP_ERR_WIFI_STATE) - and after a failed network the core
    // keeps retrying it by itself every ~3 s (auto-reconnect). Stop that
    // first: on 2026-10-21 every scan failed this way, and with the hotspot
    // it had been on switched off, the clock never tried the home network.
    WiFi.disconnect(false, false);
    int16_t started = WiFi.scanNetworks(true /*async*/, false, false, PICK_SCAN_MS_PER_CH);
    if (started == WIFI_SCAN_FAILED) {
        String heard;
        std::vector<int> order = rankKnownNetworks(cfg, 0, heard);   // saved order
        int slot = order[g_retryCount % order.size()];
        if (slot == g_joinSlot && order.size() > 1) slot = order[(g_retryCount + 1) % order.size()];   // not the one that just failed
        DiagnosticLog::record("WIFI", Texts::logNetworkScanCouldNotStartTryingNetwork, wifiSsidAt(cfg, slot));
        beginSlot(cfg, slot);
        return;
    }
    g_pickScanRunning = true;
    g_pickScanStartedMs = Uptime::ms();
}

void WiFiManager::startAP(AppConfig& cfg) {
    // Already the clock's own Wi-Fi: nothing to do. Up as the setup one ("...-Setup",
    // startAPPortal() - no network could be joined): started again under the clock's name now.
    // Until 2026-11-20 it stayed "...-Setup" after the clock got back onto its home Wi-Fi - found
    // at the parents' (2.1.2, 9 days up, its page saying "JewishClock"); drill setup_then_back.
    if (g_apActive && g_syncedApUp) return;
    if (g_apActive) {
        CLOCK_LOGF("WiFi", Texts::logOwnWifiWasSetupNameRenamedToClocks);
        dnsServer.stop();
    }
    g_diagApRebuildCount++;

    // cfg.projectName already defaults to "JewishClock" and is normalized to a
    // prefix-free identifier, so use it directly - prepending AP_SSID_PREFIX here
    // would double up the branding (e.g. "JewishClock-JewishClock").
    String apName = String(cfg.projectName);
    // A name kept from an older version may be longer than an SSID can be (the
    // page asks for a shorter one); the radio gets what it takes. ASCII only.
    if (apName.length() > (unsigned)WIFI_SSID_MAX_BYTES) apName.remove(WIFI_SSID_MAX_BYTES);
    int channel = WiFi.channel(); // Get the channel we are connected on

    CLOCK_LOGF("WiFi", Texts::logStartingSynchronizedAccessPoint, apName.c_str(), channel);

    WiFi.mode(WIFI_AP_STA);
    // With STA already connected, calling softAP directly will implicitly
    // switch to WIFI_AP_STA mode without causing an interface restart.
    // WiFi.mode(WIFI_AP_STA);
    if (!WiFi.softAP(apName.c_str(), apPassword(), channel))   // (the rest goes on: the home network is up)
        DiagnosticLog::record("WIFI", Texts::logClocksOwnWifiCouldNotStart, apName.c_str(), Texts::logSoftAccessPointRefused, (unsigned)strlen(apPassword()), channel);

    delay(100); // Allow radio to stabilize
    IPAddress apIP = WiFi.softAPIP();
    CLOCK_LOGF("WiFi", Texts::logAccessPointActiveAtAddress, apIP.toString().c_str());

    if (!dnsServer.start(53, "*", apIP))
        DiagnosticLog::record("WIFI", Texts::logClocksOwnWifiCouldNotStart, apName.c_str(), Texts::logNameServerForSetupPagePopupDidNotStart,
                              (unsigned)strlen(apPassword()), channel);
    g_apActive = true;
    g_syncedApUp = true;

    // Start the web server now that both interfaces are ready
    WebUI::startServer(cfg);
}

void WiFiManager::startAPPortal(AppConfig& cfg) {
    if (g_apActive) return;
    WiFi.mode(WIFI_AP); // Use pure AP mode for stability
    CLOCK_LOGF("WiFi", Texts::logStartingAccessPointSetupPortal);

    g_apActive = true;
    g_cfgPtr = &cfg;
    server = WebUI::getAsyncServer(); // Shared instance

    String apName = String(AP_SSID_PREFIX) + "Setup";
    // Configure AP with specific IP
    WiFi.softAPConfig(OWN_NETWORK_ADDRESS, OWN_NETWORK_ADDRESS, IPAddress(255, 255, 255, 0));
    if (!WiFi.softAP(apName.c_str(), apPassword()))   // nobody can reach the setup page: the line is all there is
        DiagnosticLog::record("WIFI", Texts::logClocksOwnWifiCouldNotStart, apName.c_str(), Texts::logSoftAccessPointRefused, (unsigned)strlen(apPassword()), 1);

    delay(100); // Give AP time to start
    IPAddress apIP = WiFi.softAPIP();
    CLOCK_LOGF("WiFi", Texts::logAccessPointActiveAtAddressWithName, apName.c_str(), apIP.toString().c_str());

    if (!dnsServer.start(53, "*", apIP))
        DiagnosticLog::record("WIFI", Texts::logClocksOwnWifiCouldNotStart, apName.c_str(), Texts::logNameServerForSetupPagePopupDidNotStart,
                              (unsigned)strlen(apPassword()), 1);

    static bool portalRoutesRegistered = false;

    if (!portalRoutesRegistered) {
        // Setup portal routes
        WebUI::route(Access::Need::Page, "/", HTTP_GET, [&cfg](AsyncWebServerRequest *request) {
            // Force the browser to use the local IP instead of the captive portal detection domain
            if (request->host() != WiFi.softAPIP().toString()) {
                request->redirect("http://" + WiFi.softAPIP().toString() + "/");
                return;
            }
            
            String html = String(portal_html);
            html.replace("<<PROJECT_NAME>>", StringTools::formatProjectName(cfg.projectName));
            html.replace("<<SSID_MAX>>", String(WIFI_SSID_MAX_BYTES));   // Config.h LIMITS (the form counts letters; /save checks bytes)
            html.replace("<<PASS_MAX>>", String(WIFI_PASSWORD_MAX_CHARS));
            html.replace("<<MAIL_MAX>>", String(MAIL_ADDRESS_MAX_CHARS));
            // The texts of Texts.h: a name in the raw string would reach the page as written (check_rules.py rule 1h)
            html.replace("<<PASS_HINT>>", StringTools::htmlAttr(Texts::answerSetupPagePasswordLabelNoneForOpenNetwork));
            html.replace("<<MAIL_HINT>>", StringTools::htmlAttr(Texts::answerSetupPageEmailForUpdateNoticesLabel));
            request->send(200, "text/html", html);
        }).setFilter(ON_AP_FILTER);

        WebUI::route(Access::Need::Page, "/save", HTTP_POST, [](AsyncWebServerRequest *request) {
            String ssid = request->arg("ssid");
            String pass = request->arg("password");
            String mail = request->arg("mail");   // optional: update emails (UpdateMail.h) - its code once online
            mail.trim();
            mail.toLowerCase();
            // Config.h LIMITS: refused, never cut (2026-11-13). No minimum for the
            // password - the home network's own business.
            String why = ssid.isEmpty() ? String(Texts::answerSetupNetworkNameNeeded)
                : !StringTools::asciiPlain(ssid.c_str()) ? Texts::fill(Texts::answerWifiNetworkFieldOnlyPlainCharacters, Texts::answerLabelSetupNetworkName) + "."
                : !StringTools::asciiPlain(pass.c_str()) ? Texts::fill(Texts::answerWifiNetworkFieldOnlyPlainCharacters, Texts::answerLabelSetupPassword) + "."
                : ssid.length() > (unsigned)WIFI_SSID_MAX_BYTES
                ? Texts::fill(Texts::answerSetupNetworkNameTooLong, Storage::textLimitText(WIFI_SSID_MAX_BYTES, false))
                : pass.length() > (unsigned)WIFI_PASSWORD_MAX_CHARS
                ? Texts::fill(Texts::answerSetupPasswordTooLong, Storage::textLimitText(WIFI_PASSWORD_MAX_CHARS, false))
                : mail.length() ? UpdateMail::addressProblem(mail)
                : String();
            if (why.length()) {
                WebUI::logRefusal(request, 400, why);   // the reason, not the page around it
                request->send(400, "text/html", /* REFUSAL_LOGGED */ "<html><body style='font-family:sans-serif; text-align:center; padding-top:50px;'><h2>" + String(Texts::answerSetupNotSaved) + "</h2><p>"
                              + why + "</p><p><a href='/'>" + Texts::answerSetupPageBackLink + "</a></p></body></html>");
                return;
            }

            CLOCK_LOGF("WiFi", Texts::logPortalSetupNetworkName, ssid.c_str());   // never the password (Storage.cpp load)

            // Into the slot that already has this name (new password), else
            // the first free one, else the last - the others are kept, so
            // setting the clock up somewhere new doesn't forget home.
            // Not saved: put back, said, no restart (it would come back with nothing to join)
            String failed = Storage::changeAndSave(*g_cfgPtr, [&](AppConfig& c) {
                int slot = -1;
                for (int i = 0; i < WIFI_NETWORKS && slot < 0; i++) if (ssid == wifiSsidAt(c, i)) slot = i;
                for (int i = 0; i < WIFI_NETWORKS && slot < 0; i++) if (!wifiSsidAt(c, i)[0]) slot = i;
                if (slot < 0) slot = WIFI_NETWORKS - 1;
                // A different network in that slot: its place is unknown (looked
                // up when joined). Directly - the clock restarts right after this.
                if (ssid != wifiSsidAt(c, slot)) memset(&c.places[slot], 0, sizeof(Place));
                StringTools::utf8Cut(wifiSsidAt(c, slot), sizeof(c.wifiSSID), ssid.c_str(), sizeof(c.wifiSSID) - 1);
                StringTools::utf8Cut(wifiPasswordAt(c, slot), sizeof(c.wifiPassword), pass.c_str(), sizeof(c.wifiPassword) - 1);
                if (mail.length()) {   // no internet here yet: the code goes there once the clock is online
                    StringTools::utf8Copy(c.mailPending, mail.c_str());
                    c.mailAskCode = true;
                }
            });
            if (failed.length()) {
                WebUI::logRefusal(request, 500, failed);
                request->send(500, "text/html", /* REFUSAL_LOGGED */ "<html><body style='font-family:sans-serif; text-align:center; padding-top:50px;'><h2>" + String(Texts::answerSetupNotSaved) + "</h2><p>"
                              + failed + "</p><p><a href='/'>" + Texts::answerSetupPageBackLink + "</a></p></body></html>");
                return;
            }

            // The clock's name on the network (its mDNS name follows the clock's
            // name - "jewishclock" was fixed here until 2026-11-07), and the
            // page goes there after the 10 s it says (it reloaded the setup
            // page after 5 s - gone with the setup Wi-Fi).
            String host = makeMdnsHost(g_cfgPtr->projectName) + ".local";
            String html = "<html><head><meta http-equiv='refresh' content='" + String(SETUP_REDIRECT_AFTER_SECONDS) + ";url=http://" + host + "/'></head>";
            html += "<body style='font-family:sans-serif; text-align:center; padding-top:50px;'>";
            html += String("<h2>") + Texts::answerSetupSettingsSaved + "</h2>";
            html += "<p>" + Texts::fill(Texts::answerSetupConnectingToNetwork, "<b>" + ssid + "</b>") + "</p>";
            html += String("<p>") + Texts::answerSetupHotspotClosingSoon + "</p>";
            html += "<p>" + Texts::fill(Texts::answerSetupRedirectToClockInSeconds, "<a href='http://" + host + "/'>" + host + "</a>",
                                        String(SETUP_REDIRECT_AFTER_SECONDS)) + "</p>";
            html += String("<p>") + Texts::answerSetupOtherwiseCheckRouterForAddress + "</p>";
            html += "</body></html>";

            request->send(200, "text/html", html);

            // The only call into setState() from outside loop()/WiFiEventHandler()
            // (both already-guarded) - this one runs on the AsyncTCP task, so it
            // needs its own explicit guard. setState() itself never takes this
            // lock (see WiFiLock.h) specifically so this doesn't deadlock.
            { WiFiLock::Guard guard; setState(WiFiState::RESTART_PENDING); }
        }).setFilter(ON_AP_FILTER);

        // Any attempt to load index.html on AP should redirect to the portal root
        WebUI::route(Access::Need::Page, "/index.html", HTTP_GET, [](AsyncWebServerRequest *request) {
            request->redirect("/");
        }).setFilter(ON_AP_FILTER);

        // API routes would need to be added here too, but for now just redirect to setup
        WebUI::route(Access::Need::Page, "/wifi-scan", HTTP_GET, [](AsyncWebServerRequest *request) {
            int n = WiFi.scanComplete();
            if (n == -2) {
                CLOCK_LOGF("WiFi", Texts::logNetworkScanRequestedByPageStartingAsyncScan);
                WiFi.scanNetworks(true, false, false, 100); 
                request->send(200, "application/json", "{\"networks\":[], \"status\":\"scanning\"}");
                return;
            }
            if (n == -1) {
                request->send(200, "application/json", "{\"networks\":[], \"status\":\"scanning\"}");
                return;
            }

            JsonDocument doc;
            JsonArray networks = doc["networks"].to<JsonArray>();
            for (int i = 0; i < n; i++) {
                JsonObject net = networks.add<JsonObject>();
                net["ssid"] = WiFi.SSID(i);
                net["rssi"] = WiFi.RSSI(i);
                net["secure"] = (WiFi.encryptionType(i) != WIFI_AUTH_OPEN);
            }
            WebUI::sendJson(request, doc);
            WiFi.scanDelete(); // Clear for next time
        }).setFilter(ON_AP_FILTER);

        // Catch-all for AP mode to handle captive portal detection and other requests
        WebUI::notFound([](AsyncWebServerRequest *request) {
            if (ON_AP_FILTER(request)) {
                // Redirect any other request to the portal root IP.
                request->redirect("http://192.168.4.1/");
            } else {
                WebUI::refuse(request, 404, Texts::answerNotFound);   // answered: it hung unanswered until the client gave up
            }
        });

        portalRoutesRegistered = true;
    }

    // Centralize server startup via WebUI
    WebUI::startServer(cfg);
}

// ── Read-only diagnostic getters ─────────────────────────────────────────────
uint32_t WiFiManager::getDisconnectCount()      { WiFiLock::Guard g; return g_diagDisconnectCount; }
uint32_t WiFiManager::getReconnectCount()       { WiFiLock::Guard g; return g_diagReconnectCount; }
uint32_t WiFiManager::getApRebuildCount()       { WiFiLock::Guard g; return g_diagApRebuildCount; }
uint32_t WiFiManager::getLastReconnectChainMs() { WiFiLock::Guard g; return g_diagLastReconnectChainMs; }
