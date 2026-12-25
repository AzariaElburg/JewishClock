#include "NetHealth.h"
#include "Config.h"
#include "Calendar.h"
#include "DiagnosticLog.h"
#include "Texts.h"
#include "Tunables.h"
#include "Uptime.h"
#include "NetProbe.h"
#include <HTTPClient.h>
#include <atomic>

// === TUNABLES ===  (rule: see Config.h header)
static const size_t ANSWER_EXCERPT_LENGTH_BYTES = 48;   // how much of an answer's start is quoted in a log line
static const int64_t PROBE_MIN_GAP_MS  = 60LL * 1000;   // the internet check, at most this often
static const int64_t PROBE_TIMEOUT_MS  = 5LL * 1000;    // the web check's answer within this, or no internet
TUNABLE_SHARED(PROBE_MIN_GAP_MS)
// A server's "wait": this much longer, at least WAIT_MARGIN_MIN_MS (waitUntilMs()).
static const int64_t WAIT_MARGIN_PERCENT = 10;
static const int64_t WAIT_MARGIN_MIN_MS  = 60LL * 1000;
TUNABLE_SHARED(WAIT_MARGIN_PERCENT) TUNABLE_SHARED(WAIT_MARGIN_MIN_MS)
// The ping: a reply within this from any of the addresses (a round trip across the world is ~300 ms; a slow
// mobile link a second or two).
static const int64_t PING_WAIT_MS = 3LL * 1000;
// A network that answers no ping while the web check works: ping tried again after this (and on the next network).
static const int64_t PING_BLOCKED_RETRY_MS = 24LL * 3600 * 1000;
// A check name's answer within this - lwIP itself gives up first (4 tries, ~7 s per name server, up to 3 of them).
static const int64_t NAME_CHECK_WAIT_MS = 25LL * 1000;
static const int64_t NAMES_UNTOLD_LOG_GAP_MS = 60LL * 60 * 1000;   // "names could not be told" in the log at most this often
TUNABLE_SHARED(PING_WAIT_MS) TUNABLE_SHARED(NAME_CHECK_WAIT_MS)
// One check (ping, then the web check) must be over before the next may start
static_assert(PROBE_MIN_GAP_MS > PING_WAIT_MS + PROBE_TIMEOUT_MS, "a check takes longer than the gap between checks");

namespace {
std::atomic<int64_t> s_lastHeardMs{0};     // uptime of the last answer from any server (0: none yet)
std::atomic<int64_t> s_lastProbeMs{0};
std::atomic<bool>    s_probeWanted{false};
std::atomic<int64_t> s_lastProbeDoneMs{0};   // uptime the last check finished
std::atomic<bool>    s_down{false};        // the last check found nothing
std::atomic<int64_t> s_downSinceMs{0};     // uptime the first check of this outage found nothing (0: none)
std::atomic<bool>    s_outageEndedByAnswer{false};   // heard() ended an outage: its end still to log (probeInTask())
DiagnosticLog::Streak s_probeStreak{1};
// Ping blocked on this network (the web check answers, no ping does): since when (uptime), 0 = not blocked.
std::atomic<int64_t> s_pingBlockedSinceMs{0};
// The names: the last decided verdict, and when a check last finished deciding about them.
std::atomic<uint8_t> s_names{(uint8_t)NetHealth::Names::NOT_DECIDED};
std::atomic<int64_t> s_namesCheckedMs{0};
std::atomic<bool>    s_namesDown{false};
DiagnosticLog::Streak s_namesStreak{1};
// Who asked for the check that has not run yet (NetHealth.h Asker): a bit each, and the first to ask.
std::atomic<uint32_t> s_askerMask{0};
std::atomic<int>      s_firstAsker{-1};

void noteAsker(NetHealth::Asker a) {
    int none = -1;
    s_firstAsker.compare_exchange_strong(none, (int)a);
    s_askerMask |= 1u << (unsigned)a;
}

const char* askerText(int a) {
    switch ((NetHealth::Asker)a) {
        case NetHealth::Asker::TIME_SERVER:       return Texts::logInternetCheckAskerTimeServer;
        case NetHealth::Asker::TIME_SERVER_NAME:  return Texts::logInternetCheckAskerTimeServerName;
        case NetHealth::Asker::CALENDAR_DOWNLOAD: return Texts::logInternetCheckAskerCalendarDownload;
        case NetHealth::Asker::PLACE_LOOKUP:      return Texts::logInternetCheckAskerPlaceLookup;
        case NetHealth::Asker::UPDATE_FEED:       return Texts::logInternetCheckAskerUpdateFeed;
        case NetHealth::Asker::UPDATE_DOWNLOAD:   return Texts::logInternetCheckAskerUpdateDownload;
        case NetHealth::Asker::MAIL_SERVICE:      return Texts::logInternetCheckAskerMailService;
        case NetHealth::Asker::EARLIER_CHECK:     return Texts::logInternetCheckAskerEarlierCheck;
        case NetHealth::Asker::COUNT:             break;
    }
    return Texts::logInternetCheckAskerEarlierCheck;
}

// The check that is about to run, in the log, with who asked for it. A check the earlier one's watching repeats (while
// the internet or the names stay down, every PROBE_MIN_GAP_MS): at most hourly, with how many like it came between.
void logCheckStarted() {
    uint32_t mask = s_askerMask.exchange(0);
    int first = s_firstAsker.exchange(-1);
    if (first < 0 || !mask) return;
    int more = __builtin_popcount(mask) - 1;
    char who[160];   // the first to ask, and how many more (the longest cause text + the count's words)
    int n = snprintf(who, sizeof who, "%s", askerText(first));
    if (more > 0 && n > 0 && n < (int)sizeof who) snprintf(who + n, sizeof who - n, Texts::logInternetCheckAskedByMore, more);
    if (mask == (1u << (unsigned)NetHealth::Asker::EARLIER_CHECK))
        DiagnosticLog::recordLimited("internet-check-watching", NAMES_UNTOLD_LOG_GAP_MS, "Net", Texts::logInternetCheckStartedAfter, who);
    else
        DiagnosticLog::record("Net", Texts::logInternetCheckStartedAfter, who);
}

String pingAddressList() {
    String s;
    for (int i = 0; i < NetProbe::pingAddressCount(); i++) { if (i) s += ", "; s += NetProbe::pingAddress(i); }
    return s;
}

// One check name asked (NetProbe.h): ADDRESS / NONE decide; FROM_MEMORY / NOT_ASKED don't (`why` says what happened).
NetProbe::Asked askName(const char* name, String& why) {
    int err = 0;
    int64_t took = 0;
    NetProbe::Asked a = NetProbe::askName(name, NAME_CHECK_WAIT_MS, err, took);
    char b[96];
    switch (a) {
        case NetProbe::Asked::ADDRESS: case NetProbe::Asked::FROM_MEMORY: break;
        case NetProbe::Asked::NOT_ASKED:
            if (err) { snprintf(b, sizeof b, Texts::logNameCheckNotAskedBecause, NetHealth::lwipErrName(err)); why = b; }
            else why = Texts::logNameCheckNotAsked;
            break;
        case NetProbe::Asked::NONE:
            if (took >= NAME_CHECK_WAIT_MS) snprintf(b, sizeof b, Texts::logNameCheckNoAnswerWithin, name, (long long)(NAME_CHECK_WAIT_MS / 1000));
            else snprintf(b, sizeof b, Texts::logNameCheckNoAddressAfter, name, (long long)took);
            why = b;
            break;
    }
    return a;
}

// The names' verdict: the first check name that gets a real answer decides; answers from memory are passed over.
void checkNames() {
    static const char* const NAMES[] = NAME_CHECK_NAMES;
    NetHealth::Names v = NetHealth::Names::UNKNOWN;
    String why;
    for (const char* n : NAMES) {
        NetProbe::Asked a = askName(n, why);
        if (a == NetProbe::Asked::ADDRESS) { v = NetHealth::Names::WORK; break; }
        if (a == NetProbe::Asked::NONE) { v = NetHealth::Names::DOWN; break; }
    }
    if (v == NetHealth::Names::WORK) {
        s_namesStreak.ok("Net", Texts::logNameServiceStreakName);
        s_namesDown = false;
    } else if (v == NetHealth::Names::DOWN) {
        s_namesStreak.fail("Net", Texts::logNameServiceStreakName, why.c_str());
        s_namesDown = true;
    } else {
        // could not tell (rule 3: "nothing heard" is not "fine") - said, and the last verdict kept
        DiagnosticLog::recordLimited("names-unknown", NAMES_UNTOLD_LOG_GAP_MS, "Net", Texts::logNameCheckCouldNotTell, why.length() ? why.c_str() : Texts::logNameCheckEveryNameFromMemory);
    }
    s_names = (uint8_t)v;
    s_namesCheckedMs = Uptime::ms();
}
}  // namespace

namespace NetHealth {

int64_t waitUntilMs(int64_t seconds) {
    int64_t ms = (seconds > 0 ? seconds : 0) * 1000;
    int64_t margin = ms * WAIT_MARGIN_PERCENT / 100;
    return Uptime::ms() + ms + (margin > WAIT_MARGIN_MIN_MS ? margin : WAIT_MARGIN_MIN_MS);
}

void heard() {
    s_lastHeardMs = Uptime::ms();
    s_downSinceMs = 0;
    // An outage ended by any answer (a download got through before the next check): its end goes to the log too -
    // written by the download task, the streak's one writer (probeInTask()). Until 2026-12-06 only the check's own
    // answer wrote it, so an outage ended by Hebcal's answer had no end in the log (resilience internet_outage).
    if (s_down.exchange(false)) { s_outageEndedByAnswer = true; Calendar::wakeTask(); }
}

void requestEnded(int httpCode, Asker asker) {
    if (httpCode > 0) heard();   // it answered: the internet is there
    else probeWanted(asker);     // nothing answered: the internet, or only that server? (NetHealth.h)
}

int64_t downForMs() {
    int64_t since = s_downSinceMs.load();
    return s_down.load() && since ? Uptime::ms() - since : 0;
}

void loop(bool onNetwork) {
    if (!onNetwork) {   // no network: said by the Wi-Fi's own state, nothing to ask through
        s_pingBlockedSinceMs = 0;   // the next network is another one: ping tried there first
        return;
    }
    // At most every PROBE_MIN_GAP_MS; the first answer ends it (heard()). Nothing is checked while nothing needs
    // the internet (the user, 2026-12-06: a check on its own is a test's thing - the clock checks when one of
    // its requests fails, to tell that service's fault from the internet's).
    if (s_down.load() || s_namesDown.load()) probeWanted(Asker::EARLIER_CHECK);
}

bool heardSince(int64_t uptimeMs) {
    int64_t t = s_lastHeardMs.load();
    return t > 0 && t >= uptimeMs;
}

bool checkedDownSince(int64_t uptimeMs) { return s_down.load() && s_lastProbeDoneMs.load() >= uptimeMs; }

Names namesSince(int64_t uptimeMs) {
    return s_namesCheckedMs.load() >= uptimeMs && s_namesCheckedMs.load() > 0 ? (Names)s_names.load() : Names::NOT_DECIDED;
}

bool namesDown() { return s_namesDown.load(); }

void namesWorked() {
    if (!s_namesDown.exchange(false)) return;
    s_names = (uint8_t)Names::WORK;
    s_namesCheckedMs = Uptime::ms();
    // its line in the log comes with the next check (the streak's one writer is the download task)
}

bool pingBlocked() { return s_pingBlockedSinceMs.load() > 0; }

void checkNow(Asker asker) {
    noteAsker(asker);
    if (s_probeWanted.exchange(true)) return;
    Calendar::wakeTask();
}

bool down() { return s_down.load(); }

void probeWanted(Asker asker) {
    int64_t last = s_lastProbeMs.load();
    if (last && Uptime::ms() - last < PROBE_MIN_GAP_MS) return;
    noteAsker(asker);
    if (s_probeWanted.exchange(true)) return;
    Calendar::wakeTask();
}

void probeInTask() {
    if (s_outageEndedByAnswer.exchange(false)) s_probeStreak.ok("Net", Texts::logInternetCheckStreakName);
    if (!s_probeWanted.exchange(false)) return;
    s_lastProbeMs = Uptime::ms();
    logCheckStarted();
    bool up = false, pinged = false;
    String why;
    // 1. the ping, by address - unless this network is known to answer none (then again after a day)
    int64_t blockedSince = s_pingBlockedSinceMs.load();
    if (!blockedSince || Uptime::ms() - blockedSince >= PING_BLOCKED_RETRY_MS) {
        int err = 0;
        int from = NetProbe::pingRound(PING_WAIT_MS, err);
        pinged = true;
        char b[160];
        if (from >= 0) {
            up = true;
            if (blockedSince) { s_pingBlockedSinceMs = 0; DiagnosticLog::record("Net", Texts::logInternetCheckPingAnswersAgain, NetProbe::pingAddress(from)); }
        } else if (err != 0) {
            snprintf(b, sizeof b, Texts::logInternetCheckPingNotSent, lwipErrName(err));
            why = b;
        } else {
            snprintf(b, sizeof b, Texts::logInternetCheckNoPingAnswer, pingAddressList().c_str(), (long long)PING_WAIT_MS);
            why = b;
        }
    }
    // 2. no ping answer: the web check (by name) - a network that blocks ping, or the internet really gone
    if (!up) {
        HTTPClient http;
        http.setConnectTimeout((int32_t)PROBE_TIMEOUT_MS);
        http.setTimeout((uint16_t)PROBE_TIMEOUT_MS);
        const int64_t webFrom = Uptime::ms();
        http.begin(CONNECTIVITY_CHECK_URL);
        int code = http.GET();
        http.end();
        // Its own answer only (2026-12-13, the proxy audit: any answer counted - a login page after a router reset
        // made every silent time server look faulty in turn)
        if (code == CONNECTIVITY_CHECK_CODE) {
            up = true;
            if (pinged && !s_pingBlockedSinceMs.load()) {   // the web works, no ping does: ping blocked here
                s_pingBlockedSinceMs = Uptime::ms();
                DiagnosticLog::record("Net", Texts::logInternetCheckPingBlockedHere, (long long)(PING_BLOCKED_RETRY_MS / 3600000));
            }
        } else {
            // what didn't answer, how, after how long (a router down: no route; its DNS gone: no name...)
            char other[160];
            snprintf(other, sizeof other, Texts::logInternetCheckAnsweredInItsPlace, code, CONNECTIVITY_CHECK_CODE);
            String web = code > 0
                ? String(other)
                : String(Texts::logInternetCheckNothingAnswered) + ": "
                    + describeFailure(code, hostOf(CONNECTIVITY_CHECK_URL), Uptime::ms() - webFrom);
            why = why.length() ? why + "; " + web : web;
        }
    }
    s_lastProbeDoneMs = Uptime::ms();
    if (up) {   // the internet is there - the silence is the server's, or the names'
        s_probeStreak.ok("Net", Texts::logInternetCheckStreakName);
        heard();
        checkNames();   // 3. with the internet there: do names work?
    } else {
        s_probeStreak.fail("Net", Texts::logInternetCheckStreakName, why.c_str());
        int64_t zero = 0;
        s_downSinceMs.compare_exchange_strong(zero, s_lastProbeMs.load());   // the outage's first check
        s_down = true;
    }
}

String describeFailure(int httpCode, const String& host, int64_t tookMs, const char* tlsWhy) {
    char b[200];
    if (httpCode > 0) snprintf(b, sizeof b, Texts::logHttpAnswerCodeFromAddressAfterMilliseconds, httpCode, host.c_str(), (long long)tookMs);
    // -1: the library's "connection refused" for every failed connect - silence, a refusal and an unknown name alike
    // (HTTPClient::connect()); said as what it is (2026-12-06: the router outage read "connection refused")
    else snprintf(b, sizeof b, Texts::logRequestFailedToAddressAfterMilliseconds,
                  httpCode == HTTPC_ERROR_CONNECTION_REFUSED ? (const char*)Texts::logRequestNoConnection : HTTPClient::errorToString(httpCode).c_str(), httpCode,
                  tlsWhy && *tlsWhy ? Texts::logSecureConnectionLabel : "", tlsWhy ? tlsWhy : "", host.c_str(), (long long)tookMs);
    return String(b);
}

String describeAnswer(const char* what, const String& payload) {
    String start;
    for (size_t i = 0; i < payload.length() && start.length() < ANSWER_EXCERPT_LENGTH_BYTES; i++) {   // the first bytes, printable
        char c = payload[i];
        start += (c >= 32 && c < 127) ? c : (c == '\n' || c == '\r' || c == '\t') ? ' ' : '?';
    }
    char b[160];
    snprintf(b, sizeof b, Texts::logAnswerBytesAndBeginning, what, (unsigned)payload.length(), start.c_str());
    return String(b);
}

String hostOf(const String& url) {
    int s = url.indexOf("://");
    int from = s < 0 ? 0 : s + 3, to = url.indexOf('/', from);
    return url.substring(from, to < 0 ? url.length() : to);
}

const char* lwipErrName(int err) {
    // lwIP's err.h numbers (fixed since 1.4; the same in ESP-IDF 5.5's lwIP)
    static const char* const names[] = { "ERR_OK", Texts::logNetworkErrorOutOfMemory, Texts::logNetworkErrorBufferError, Texts::logNetworkErrorTimeout,
        Texts::logNetworkErrorNoRoute, Texts::logNetworkErrorInProgress, Texts::logNetworkErrorIllegalValue, Texts::logNetworkErrorWouldBlock,
        Texts::logNetworkErrorAddressInUse, Texts::logNetworkErrorAlreadyConnecting, Texts::logNetworkErrorAlreadyConnected, Texts::logNetworkErrorNotConnected,
        Texts::logNetworkErrorLowLevelInterface, Texts::logNetworkErrorConnectionAborted, Texts::logNetworkErrorConnectionReset, Texts::logNetworkErrorConnectionClosed,
        Texts::logNetworkErrorIllegalArgument };
    if (err <= 0 && -err < (int)(sizeof names / sizeof names[0])) return names[-err];
    static char other[16];
    snprintf(other, sizeof other, Texts::logNetworkErrorUnknownCode, err);
    return other;
}

}  // namespace NetHealth
