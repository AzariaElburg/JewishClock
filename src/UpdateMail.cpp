// =============================================================================
// UpdateMail.cpp - update emails; see UpdateMail.h
// =============================================================================
#include "UpdateMail.h"
#include "SettingsLock.h"
#include "Problems.h"

#include <ArduinoJson.h>
#include <HTTPClient.h>
#include <LittleFS.h>
#include <WiFiClientSecure.h>
#include <Preferences.h>
#include <esp_system.h>
#include <atomic>
#include <mutex>

#include "Calendar.h"
#include "DiagnosticLog.h"
#include "FileTools.h"
#include "GoogleRoots.h"
#include "NTPManager.h"
#include "NetHealth.h"
#include "Storage.h"
#include "StringTools.h"
#include "Texts.h"
#include "Tunables.h"
#include "Uptime.h"
#include "ServerWaits.h"
#include "WiFiManager.h"

// === TUNABLES ===
static const int64_t MAIL_LOOP_MINIMUM_GAP_MS = 500;   // the mail step runs at most this often
// An update email the service couldn't take (no internet, the service down, its daily limit): again
// after this, doubling while it fails, at most MAIL_RETRY_MAX_MS. Kept until sent (MAIL_QUEUE_PATH).
static const int64_t MAIL_RETRY_FIRST_MS = 10LL * 60 * 1000;
static const int64_t MAIL_RETRY_MAX_MS   = 6LL * 3600 * 1000;
TUNABLE_SHARED(MAIL_RETRY_FIRST_MS)
// Where the clock's id lives (clockId()): the chip's NVS, not LittleFS - never changed once there
static const char* const MAIL_ID_NVS_KEY = "mailId";
// One request to the service, answer included (Google's script answers through a redirect; a few s).
static const uint16_t MAIL_REQUEST_TIMEOUT_MS = 20000;
// The service's own "wait" (HTTP 429/503 Retry-After, or its answer's retryAfter - Code.gs withWait()):
// obeyed, at most this long (a wrong answer mustn't silence the emails for weeks); without a number, this.
static const int64_t MAIL_HOLD_MAX_S     = 2LL * 24 * 3600;
static const int64_t MAIL_HOLD_DEFAULT_S = 5LL * 60;
// The queue line's kind (MAIL_QUEUE_PATH: "<kind> <version>[ <back to>]") - also the service's "result".
// Data, not words: written and read through these two names only, the space added apart (a literal
// "installed " reads like a message - the scrambled compliance build shifted it and the email was dropped).
static const char* const KIND_INSTALLED = "installed";
static const char* const KIND_FAILED    = "failed";
// The daily question "do my emails still go out?" (the user, 2026-11-28: an email's Stop link must show on
// the clock): this long after the start, then every MAIL_STATUS_EVERY_MS; not answered, again after
// MAIL_STATUS_RETRY_MS.
static const int64_t MAIL_STATUS_FIRST_MS = 3LL * 60 * 1000;
static const int64_t MAIL_STATUS_EVERY_MS = 24LL * 3600 * 1000;
static const int64_t MAIL_STATUS_RETRY_MS = 3600LL * 1000;
TUNABLE_SHARED(MAIL_STATUS_FIRST_MS)

namespace {

enum class Kind { None, Register, Confirm, Stop, Notify, Status };
struct Job    { Kind kind = Kind::None; String url, body, what; };
struct Result { Kind kind = Kind::None; int http = 0; bool ok = false; String error, key, email, how; int triesLeft = -1; };

std::mutex s_lock;
Job    s_job;                   // given to the download task
Result s_result;                // its answer, for the main loop
bool   s_haveResult = false;
UpdateMail::Status s_status{"idle", "", true};
std::atomic<bool> s_busy{false};   // a request given out and not yet answered
bool   s_queueRead = false;            // MAIL_QUEUE_PATH read once at the start (main loop) ...
std::atomic<bool> s_queued{false};     // ... then kept here (Stop clears it from the web task)
Timer  s_retry;
int64_t s_retryWait = MAIL_RETRY_FIRST_MS;
const char* const MAIL_WAIT_KEY = "mail";   // the service asked us to wait: kept across a restart (ServerWaits.h)
Timer  s_statusTimer;                    // the daily question (started at the first loop())
int64_t s_statusWait = MAIL_STATUS_FIRST_MS;
// Stopped elsewhere (UpdateMail.h): MAIL_STOPPED_PATH's contents, read once at the start (main loop)
// Settings lists it, counts it and takes its "OK, seen": Problems.h "mail".
String s_stoppedTo, s_stoppedHow;        // "" = nothing to say (under s_lock)
String s_stopKey;                        // a stop not handed over yet (stop() -> loop()); under s_lock

// When the clock itself will next ask the service, without anyone pressing anything (published by loop() every
// pass, read live by questionPending()): "now" (0) for a stop or a setup-page code waiting to go, the queued update
// email's retry, else the daily question. Ignores the hold and the network: a question due while the service asked
// the clock to wait (or while offline) goes the moment that ends - it is still coming.
const int64_t NO_OWN_QUESTION = INT64_MAX;
std::atomic<int64_t> s_ownQuestionDueAtMs{NO_OWN_QUESTION};

String stoppedText(const String& to, const String& how) {   // Settings' reason: the same words every time for one stop
    return Texts::fill(how == "link" ? Texts::answerEmailStoppedByLink
                       : how == "expired" ? Texts::answerEmailStoppedExpired : Texts::answerEmailStoppedByService, to);
}

void saveStopped() {   // MAIL_STOPPED_PATH: {"to", "how"} ("seen" until 2026-12-06: Problems.h); none = nothing to say
    String to, how;
    { std::lock_guard<std::mutex> g(s_lock); to = s_stoppedTo; how = s_stoppedHow; }
    if (!to.length()) { FileTools::removeOrSay(MAIL_STOPPED_PATH, Texts::answerUpdateEmailsStopped); return; }
    JsonDocument d;
    d["to"] = to; d["how"] = how;
    FileTools::writeJsonAtomic(MAIL_STOPPED_PATH, d);
}

void forgetStopped() {   // put right: a new address confirmed, or Stop pressed here
    bool had;
    { std::lock_guard<std::mutex> g(s_lock); had = s_stoppedTo.length() > 0; s_stoppedTo = ""; s_stoppedHow = ""; }
    if (had) FileTools::removeOrSay(MAIL_STOPPED_PATH, Texts::answerUpdateEmailsStopped);
    Problems::forget(Problems::Kind::Mail);   // put right by the person at the page: seen by them (Problems.h)
}

void hold(int64_t seconds, int http) {
    if (seconds <= 0) seconds = MAIL_HOLD_DEFAULT_S;
    if (seconds > MAIL_HOLD_MAX_S) seconds = MAIL_HOLD_MAX_S;
    int64_t until = NetHealth::waitUntilMs(seconds);
    ServerWaits::hold(MAIL_WAIT_KEY, until);   // a shorter one never shortens it
    DiagnosticLog::record("MAIL", Texts::logServiceAsksClockToWait, Texts::logTheMailService, (long)seconds, http);
}

int64_t heldForS() {   // > 0: still asked to wait this long
    int64_t left = ServerWaits::untilMs(MAIL_WAIT_KEY) - Uptime::ms();
    return left > 0 ? (left + 999) / 1000 : 0;
}

String waitText() { return Texts::fill(Texts::answerEmailServiceAskedToWait, String((long)((heldForS() + 59) / 60))); }

void setStatus(const char* state, const String& message, bool ok) {
    std::lock_guard<std::mutex> g(s_lock);
    s_status.state = state;
    s_status.message = message;
    s_status.ok = ok;
}

String serviceUrl(const AppConfig& cfg) { return cfg.mailService[0] ? String(cfg.mailService) : String(UPDATE_MAIL_URL); }

// One request for the download task; false = one is still out. pageState: what the page shows while it is out
// ("sending", "confirming"), set here, before the task can answer - set after give() returned, a quick answer
// (applied meanwhile) was overwritten by it and the page said "Checking the code..." for good (2026-12-10).
bool give(Kind kind, const AppConfig& cfg, JsonDocument& body, const char* what, const char* pageState = nullptr) {
    // No clock id (the chip's NVS unusable - clockId() logs it): not sent. Sent, the service refused it and a
    // queued email was dropped as if answered (2026-12-11, a code review); now it waits like a busy one.
    if (body["clockId"].is<const char*>() && !strlen(body["clockId"].as<const char*>())) return false;
    if (s_busy.exchange(true)) return false;
    String b;
    serializeJson(body, b);
    {
        std::lock_guard<std::mutex> g(s_lock);
        s_job.kind = kind;
        s_job.url = serviceUrl(cfg);
        s_job.body = b;
        s_job.what = what;
        if (pageState) { s_status.state = pageState; s_status.message = ""; s_status.ok = true; }
    }
    Calendar::wakeTask();
    return true;
}

// A redirect's Location as a whole URL: as it came, or a path on the host that sent it.
String locationUrl(const String& from, const String& location) {
    if (!location.startsWith("/")) return location;
    int scheme = from.indexOf("://");
    int pathAt = scheme < 0 ? -1 : from.indexOf('/', scheme + 3);
    return (pathAt < 0 ? from : from.substring(0, pathAt)) + location;
}

// One request of post(): its answer's code, body (200 only) and the wait/redirect headers asked for.
// tlsWhy: a failed https connection's own reason.
int ask(WiFiClientSecure& tls, const String& url, const String* body, String& answer, String& location,
        char* tlsWhy, size_t tlsWhyLen) {
    HTTPClient http;
    http.setUserAgent("JewishClock");
    http.setFollowRedirects(HTTPC_DISABLE_FOLLOW_REDIRECTS);   // followed by post(), never by the library
    http.setTimeout(MAIL_REQUEST_TIMEOUT_MS);
    if (url.startsWith("https://")) http.begin(tls, url); else http.begin(url);
    if (body) http.addHeader("Content-Type", "application/json");
    static const char* KEEP_HEADERS[] = { "Retry-After", "Location" };
    http.collectHeaders(KEEP_HEADERS, 2);
    int code = body ? http.POST(*body) : http.GET();
    NetHealth::requestEnded(code, NetHealth::Asker::MAIL_SERVICE);   // an answer: the internet is there; none: is it?
    if (code == 429 || code == 503) hold(http.header("Retry-After").toInt(), code);   // its own "come back"
    if (code <= 0 && url.startsWith("https://") && tls.lastError(tlsWhy, tlsWhyLen) == 0) tlsWhy[0] = '\0';
    answer = code == 200 ? http.getString() : String();
    location = http.header("Location");
    http.end();
    return code;
}

// POST JSON; Google's script answers through a 302 to another host (script.googleusercontent.com), whose
// answer is then asked for with a GET of its own. Never by the library's own redirect: it sends the POST's
// Content-Type and Content-Length along on that GET, and Google refuses it with 400 - every email request
// of every clock failed so (2026-12-18, the family's clock; tried from the PC against the real service:
// those two headers 400, without them 200). Only Google is believed (GoogleRoots.h), at every step: the
// request carries the owner's address and the clock's key.
// why: a failed one's reason for the log (NetHealth::describeFailure - host, time taken, TLS: a wrong clock
// time or roots past 2036 show there).
int post(const String& url, const String& body, String& answer, String* why = nullptr) {
    const int64_t startedMs = Uptime::ms();
    WiFiClientSecure tls;
    tls.setCACert(GOOGLE_ROOTS_PEM);
    char tlsWhy[80] = "";
    String location, asked = url;
    int code = ask(tls, url, &body, answer, location, tlsWhy, sizeof tlsWhy);
    if ((code == 302 || code == 303) && location.length()) {
        asked = locationUrl(url, location);
        code = ask(tls, asked, nullptr, answer, location, tlsWhy, sizeof tlsWhy);
    }
    if (why && code != 200) *why = NetHealth::describeFailure(code, NetHealth::hostOf(asked), Uptime::ms() - startedMs, tlsWhy);
    return code;
}

String errorText(const Result& r) {
    if (r.error == "rate") return Texts::answerEmailTooManyCodesToday;
    if (r.error == "bad_email") return Texts::answerEmailServiceRefusesAddress;
    if (r.error == "blocked") return Texts::answerEmailAddressBlocked;   // its owner pressed "Never email this address again"
    if (r.error == "unreachable" || r.error == "http")
        return Texts::fill(Texts::answerEmailServiceUnreachable, r.http > 0 ? Texts::logHttpStatusPrefix + String(r.http) : HTTPClient::errorToString(r.http));
    return Texts::answerEmailServiceError;
}

String readText(const char* path) {   // "" = none, or not read whole (FileTools::readWhole: never a part of it)
    String s;
    FileTools::readWhole(path, s);
    return s;
}

void dropQueue() {
    FileTools::removeOrSay(MAIL_QUEUE_PATH, Texts::answerUpdateEmailWaitingToGo);
    s_queued = false;
    s_retryWait = MAIL_RETRY_FIRST_MS;
    s_retry.stop();
}

String clockName(const AppConfig& cfg) { return StringTools::formatProjectName(cfg.projectName); }

// The service said this clock's emails don't go out any more (stopped by an email's link, or it doesn't
// know this clock's key): forgotten here, and said until put right (UpdateMail.h).
void stoppedElsewhere(AppConfig& cfg, const Result& r) {
    String to = cfg.mailTo;
    String how = r.error == "stopped" && (r.how == "link" || r.how == "expired") ? r.how : "service";
    DiagnosticLog::record("MAIL", Texts::logUpdateEmailsStoppedElsewhere, r.error.c_str(), r.how.c_str());
    { SettingsLock::Guard g; cfg.mailTo[0] = cfg.mailKey[0] = '\0'; }
    Storage::saveConfigSoon();
    dropQueue();
    if (!to.length()) return;
    { std::lock_guard<std::mutex> g(s_lock); s_stoppedTo = to; s_stoppedHow = how; }
    saveStopped();
    Problems::happened(Problems::Kind::Mail, stoppedText(to, how), true);   // each stop counted, listed until put right
    setStatus("idle", "", true);   // Settings says it from the notice (stoppedNotice())
}

bool stoppedAnswer(const Result& r) { return r.error == "stopped" || r.error == "bad_key"; }

void apply(AppConfig& cfg, const Result& r) {
    switch (r.kind) {
    case Kind::Register:
        if (r.ok) setStatus("idle", Texts::fill(Texts::answerEmailCodeSent, String(cfg.mailPending)), true);
        else {
            { SettingsLock::Guard g; cfg.mailPending[0] = '\0'; }
            Storage::saveConfig(cfg);
            setStatus("idle", errorText(r), false);
        }
        break;
    case Kind::Confirm:
        if (r.ok && r.key.length() && r.key.length() < sizeof(cfg.mailKey)) {
            {
                SettingsLock::Guard g;
                StringTools::utf8Copy(cfg.mailTo, r.email.length() ? r.email.c_str() : cfg.mailPending);
                StringTools::utf8Copy(cfg.mailKey, r.key.c_str());
                cfg.mailPending[0] = '\0';
            }
            Storage::saveConfig(cfg);   // the user's own step: at once
            forgetStopped();
            s_statusTimer.start();
            s_statusWait = MAIL_STATUS_EVERY_MS;
            DiagnosticLog::record("MAIL", Texts::logUpdateEmailsConfirmedForThisClock);
            setStatus("idle", Texts::fill(Texts::answerEmailConfirmedUpdateEmailsGoTo, String(cfg.mailTo)), true);
        } else if (r.error == "wrong_code" && r.triesLeft > 0) {
            setStatus("idle", Texts::fill(Texts::answerEmailWrongCodeTriesLeft, String(r.triesLeft)), false);
        } else if (r.error == "wrong_code" || r.error == "expired" || r.error == "no_code") {
            { SettingsLock::Guard g; cfg.mailPending[0] = '\0'; }
            Storage::saveConfig(cfg);
            setStatus("idle", Texts::answerEmailCodeExpired, false);
        } else {
            setStatus("idle", errorText(r), false);
        }
        break;
    case Kind::Stop:
        break;   // already forgotten here (stop()); the service's answer is only logged
    case Kind::Notify:
        if (r.ok) {
            dropQueue();
        } else if (stoppedAnswer(r)) {
            stoppedElsewhere(cfg, r);   // the link in an email, or a key it doesn't know (another clock's backup)
        } else if (r.error == "bad_request") {
            DiagnosticLog::record("MAIL", Texts::logUpdateEmailNotTakenDropped, r.error.c_str());   // again = the same
            dropQueue();
        } else {
            s_retry.start();
            DiagnosticLog::record("MAIL", Texts::logUpdateEmailNotSentAgainInMinutes, r.error.c_str(),
                                  (long long)(s_retryWait / 60000));
            s_retryWait = s_retryWait * 2 > MAIL_RETRY_MAX_MS ? MAIL_RETRY_MAX_MS : s_retryWait * 2;
        }
        break;
    case Kind::Status:
        s_statusTimer.start();
        if (r.ok) s_statusWait = MAIL_STATUS_EVERY_MS;
        else if (stoppedAnswer(r)) { s_statusWait = MAIL_STATUS_EVERY_MS; stoppedElsewhere(cfg, r); }
        else s_statusWait = MAIL_STATUS_RETRY_MS;   // not answered (no internet, busy): again soon
        break;
    default: break;
    }
}

void askStatus(AppConfig& cfg) {
    JsonDocument d;
    d["action"] = "status";
    d["clockId"] = UpdateMail::clockId();
    d["key"] = cfg.mailKey;
    d["name"] = clockName(cfg);
    give(Kind::Status, cfg, d, "status");
}

// The queued update email, sent now (online, nothing else out).
void sendQueued(AppConfig& cfg) {
    String q = readText(MAIL_QUEUE_PATH);
    q.trim();
    int sp1 = q.indexOf(' '), sp2 = q.indexOf(' ', sp1 + 1);
    String kind = sp1 > 0 ? q.substring(0, sp1) : q;
    String version = sp1 > 0 ? (sp2 > 0 ? q.substring(sp1 + 1, sp2) : q.substring(sp1 + 1)) : String();
    String back = sp2 > 0 ? q.substring(sp2 + 1) : String();
    if ((kind != KIND_INSTALLED && kind != KIND_FAILED) || version.isEmpty()) {   // not ours, or unreadable: said, then dropped
        DiagnosticLog::record("MAIL", "%s", NetHealth::describeAnswer(Texts::logWaitingUpdateEmailUnreadableDropped, q).c_str());
        dropQueue();
        return;
    }
    if (!cfg.mailTo[0] || !cfg.mailKey[0]) { dropQueue(); return; }   // nobody to tell
    JsonDocument d;
    d["action"] = "notify";
    d["clockId"] = UpdateMail::clockId();
    d["key"] = cfg.mailKey;
    d["result"] = kind;
    d["version"] = version;
    d["name"] = clockName(cfg);
    if (back.length()) d["from"] = back;
    // No What's new from here: the service reads it from the version's release on the update feed (the user,
    // 2026-11-28 - a clock's words in an email to its owner could be anyone's who has the clock's key)
    if (give(Kind::Notify, cfg, d, "notify")) DiagnosticLog::record("MAIL", Texts::logUpdateEmailSent, kind.c_str(), version.c_str());
}

}  // namespace

namespace UpdateMail {

// Random, made once, kept in the chip's NVS (its own flash area: not LittleFS, so a factory reset, uploadfs
// and every update keep it; not in any backup, so a restore never copies one clock's id to another). Secret:
// with it anyone could ask for codes in this clock's name (2.3.0 - it was made from the chip's address, which
// its own Wi-Fi broadcasts). Lost only by a full erase or a new board: then a new one, and the address is
// confirmed again (the old registration expires at the service).
String clockId() {
    static char id[17] = "";
    static std::mutex m;
    std::lock_guard<std::mutex> g(m);
    if (id[0]) return String(id);
    Preferences nvs;
    String s;
    const char* step = Texts::logOpeningStorageNamespace;   // which step failed, for the log (2026-12-02)
    if (nvs.begin(CLOCK_NVS_NAMESPACE, false)) {
        step = Texts::logWritingNewClockId;
        s = nvs.getString(MAIL_ID_NVS_KEY, "");
        bool good = s.length() == 16;
        for (size_t i = 0; good && i < s.length(); i++) good = StringTools::asciiDigit(s[i]) || (s[i] >= 'a' && s[i] <= 'f');
        if (!good) {
            uint8_t r[8];
            esp_fill_random(r, sizeof(r));
            char tmp[17];
            for (int i = 0; i < 8; i++) snprintf(tmp + 2 * i, 3, "%02x", r[i]);
            s = tmp;
            if (nvs.putString(MAIL_ID_NVS_KEY, s) != s.length()) s = "";
            else DiagnosticLog::record("MAIL", Texts::logNewClockIdForUpdateEmails);
        }
        nvs.end();
    }
    if (s.length() != 16) {   // NVS unusable: none this time (asked again next time; the emails wait)
        DiagnosticLog::record("MAIL", Texts::logNoClockIdStorageCouldNotBeUsed, step, CLOCK_NVS_NAMESPACE);
        return String();
    }
    memcpy(id, s.c_str(), sizeof(id));
    return String(id);
}

String addressProblem(const String& a) {
    if ((int)a.length() > MAIL_ADDRESS_MAX_CHARS) return Texts::fill(Texts::answerEmailAddressTooLong, String(MAIL_ADDRESS_MAX_CHARS));
    int at = a.indexOf('@'), dot = a.lastIndexOf('.');
    bool ok = at > 0 && at == a.lastIndexOf('@') && dot > at + 1 && (int)a.length() - dot - 1 >= 2;
    for (size_t i = 0; ok && i < a.length(); i++) {
        char c = a[i];
        if ((uint8_t)c <= ' ' || (uint8_t)c >= 127 || strchr("<>()\",;:", c)) ok = false;
    }
    return ok ? String() : Texts::fill(Texts::answerEmailNotAnAddress, a);
}

// A refusal (Send code / Confirm) becomes the clock's status too: the page shows the status it polls,
// and a refusal only in the request's answer was overwritten by the next poll with whatever came
// before ("busy" flashed, then an hour-old "No more update emails" stood there - night run 2026-11-28).
static String refusedIf(const String& why) {
    if (why.length()) setStatus("idle", why, false);
    return why;
}
static String startCodeNow(AppConfig& cfg, const String& address);
static String confirmNow(const AppConfig& cfg, const String& code);
String startCode(AppConfig& cfg, const String& address) { return refusedIf(startCodeNow(cfg, address)); }
String confirm(const AppConfig& cfg, const String& code) { return refusedIf(confirmNow(cfg, code)); }

static String startCodeNow(AppConfig& cfg, const String& address) {
    String a = address;
    a.trim();
    a.toLowerCase();
    String why = addressProblem(a);
    if (why.length()) return why;
    if (WiFiManager::offlineForMs() > 0 || !NTPManager::isSynced()) return Texts::answerEmailClockOffline;
    if (heldForS() > 0) return waitText();
    JsonDocument d;
    d["action"] = "register";
    d["clockId"] = clockId();
    d["email"] = a;
    d["name"] = clockName(cfg);
    // The address waiting for its code: saved at once, the user's own step (2026-12-04, as stop()) - before
    // the service is asked, which answers in seconds (the round trip). Not saved: nothing asked, said why.
    String pendingBefore = cfg.mailPending;
    String failed = Storage::changeAndSave(cfg, [&](AppConfig& c) { StringTools::utf8Copy(c.mailPending, a.c_str()); });
    if (failed.length()) return failed;
    if (!give(Kind::Register, cfg, d, "register", "sending")) {
        // nothing asked: no address waiting (written with the next save - nothing depends on it)
        { SettingsLock::Guard g; StringTools::utf8Copy(cfg.mailPending, pendingBefore.c_str()); }
        Storage::saveConfigSoon();
        return Texts::answerEmailServiceBusy;
    }
    return String();
}

static String confirmNow(const AppConfig& cfg, const String& code) {
    if (!cfg.mailPending[0]) return Texts::answerEmailNoCodeAskedYet;
    String c = code;
    c.trim();
    bool digits = (int)c.length() == MAIL_CODE_DIGITS;
    for (size_t i = 0; digits && i < c.length(); i++) digits = StringTools::asciiDigit(c[i]);
    if (!digits) return Texts::fill(Texts::answerEmailCodeDigitCount, String(MAIL_CODE_DIGITS));
    if (WiFiManager::offlineForMs() > 0 || !NTPManager::isSynced()) return Texts::answerEmailClockOffline;   // the certificate needs the date
    if (heldForS() > 0) return waitText();
    JsonDocument d;
    d["action"] = "confirm";
    d["clockId"] = clockId();
    d["code"] = c;
    d["name"] = clockName(cfg);
    if (!give(Kind::Confirm, cfg, d, "confirm", "confirming")) return Texts::answerEmailServiceBusy;
    return String();
}

String stop(AppConfig& cfg) {
    // Saved at once, the user's own step (2026-12-04: saved "soon", a power cut seconds later brought the
    // address back - the service already told; found by the quick-timers loop). Not saved: nothing stopped,
    // here or at the service, and the page says why.
    String key = cfg.mailKey;
    String failed = Storage::changeAndSave(cfg, [](AppConfig& c) { c.mailTo[0] = c.mailKey[0] = c.mailPending[0] = '\0'; });
    if (failed.length()) return failed;
    if (key.length()) {   // the service told too; if it can't be reached, it just keeps a record nobody uses
        JsonDocument d;
        d["action"] = "stop";
        d["clockId"] = clockId();
        d["key"] = key;
        // Another request still out: handed over by loop() once it's back (2026-12-11, a code review: dropped,
        // the service kept the clock registered). Until a restart - the service ends a silent clock by itself.
        if (!give(Kind::Stop, cfg, d, "stop")) { std::lock_guard<std::mutex> g(s_lock); s_stopKey = key; }
    }
    if (s_queued) { FileTools::removeOrSay(MAIL_QUEUE_PATH, Texts::answerUpdateEmailWaitingToGo); s_queued = false; }
    forgetStopped();
    DiagnosticLog::record("MAIL", Texts::logUpdateEmailsStoppedInSettings);
    setStatus("idle", Texts::answerEmailUpdateEmailsStopped, true);
    return String();
}

void queueInstalled(const String& version) {
    FileTools::writeTextAtomic(MAIL_QUEUE_PATH, String(KIND_INSTALLED) + ' ' + version + '\n');
    s_queueRead = s_queued = true;
    s_retryWait = MAIL_RETRY_FIRST_MS;
    s_retry.stop();
}

void queueFailed(const String& version, const String& backTo) {
    FileTools::writeTextAtomic(MAIL_QUEUE_PATH, String(KIND_FAILED) + ' ' + version + ' ' + backTo + '\n');
    s_queueRead = s_queued = true;
    s_retryWait = MAIL_RETRY_FIRST_MS;
    s_retry.stop();
}

// The moment (uptime) the clock's own next question to the service is due, from the same conditions loop() asks by:
// a stop that found a request out, an address typed on the setup page (its code), the queued update email (its
// retry timer), else the daily question - never two kinds at once, as loop() takes them in this order.
static int64_t ownQuestionDueAtMs(const AppConfig& cfg) {
    if (!s_queueRead) return NO_OWN_QUESTION;   // the first pass reads the files and starts the daily timer
    bool stopWaiting;
    { std::lock_guard<std::mutex> g(s_lock); stopWaiting = s_stopKey.length() > 0; }
    if (stopWaiting || cfg.mailAskCode) return 0;
    int64_t now = Uptime::ms();
    if (s_queued) return s_retry.running() ? now - s_retry.elapsedMs(now) + s_retryWait : 0;
    if (cfg.mailTo[0] && cfg.mailKey[0] && s_statusTimer.running()) return now - s_statusTimer.elapsedMs(now) + s_statusWait;
    return NO_OWN_QUESTION;
}

static void loopStep(AppConfig& cfg) {
    static Timer every;
    if (every.running() && !every.passed(MAIL_LOOP_MINIMUM_GAP_MS)) return;
    every.start();
    Result r;
    bool have = false;
    {
        std::lock_guard<std::mutex> g(s_lock);
        if (s_haveResult) { r = s_result; s_haveResult = false; have = true; }
    }
    if (have) {
        apply(cfg, r);
        s_busy = false;
    }
    if (!s_queueRead) {
        s_queueRead = true;
        s_queued = LittleFS.exists(MAIL_QUEUE_PATH);
        s_statusTimer.start();
        File f = LittleFS.open(MAIL_STOPPED_PATH, "r");
        JsonDocument d;
        DeserializationError err = f ? deserializeJson(d, f) : DeserializationError(DeserializationError::Ok);
        if (f && !err) {
            String to = d["to"] | "", how = d["how"] | "";
            { std::lock_guard<std::mutex> g(s_lock); s_stoppedTo = to; s_stoppedHow = how; }
            // a version before 2026-12-06 kept "seen" in the file: carried over once (Problems.h)
            if (to.length()) Problems::carriedOver(Problems::Kind::Mail, stoppedText(to, how), d["seen"] | false, true);
        }
        // unreadable: said (2026-12-02: silent - "stopped" would then not show in Settings)
        if (f && err) DiagnosticLog::record("MAIL", Texts::logFileUnreadableStoppedNotShown, MAIL_STOPPED_PATH,
                                            (unsigned)f.size(), err.c_str());
        if (f) f.close();
    }
    if (heldForS() > 0) return;   // the service asked us to wait
    {   // a stop that found another request out (stop())
        String key;
        { std::lock_guard<std::mutex> g(s_lock); key = s_stopKey; }
        if (key.length() && !s_busy) {
            JsonDocument d;
            d["action"] = "stop";
            d["clockId"] = clockId();
            d["key"] = key;
            if (give(Kind::Stop, cfg, d, "stop")) { std::lock_guard<std::mutex> g(s_lock); s_stopKey = ""; }
            return;
        }
    }
    // An address typed on the setup page (no internet then): its code now that the clock is online
    if (cfg.mailAskCode && !s_busy && NTPManager::isSynced() && WiFiManager::offlineForMs() == 0) {
        { SettingsLock::Guard g; cfg.mailAskCode = false; }
        String why = startCode(cfg, String(cfg.mailPending));
        if (why.length()) {
            DiagnosticLog::record("MAIL", Texts::logSetupPageAddress, why.c_str());
            SettingsLock::Guard g;
            cfg.mailPending[0] = '\0';
        }
        Storage::saveConfig(cfg);
        return;
    }
    if (s_busy || !NTPManager::isSynced() || WiFiManager::offlineForMs() > 0) return;
    if (s_queued) {
        if (s_retry.running() && !s_retry.passed(s_retryWait)) return;
        sendQueued(cfg);   // its answer says "stopped" too
        return;
    }
    if (cfg.mailTo[0] && cfg.mailKey[0] && s_statusTimer.passed(s_statusWait)) askStatus(cfg);
}

void loop(AppConfig& cfg) {
    loopStep(cfg);
    // After every pass, also the passes the step skips: the due moment follows what the step just changed. A moment
    // read between a result's arrival and this line is the old one, which reads "coming" - never "not coming" too early.
    s_ownQuestionDueAtMs = ownQuestionDueAtMs(cfg);
}

bool questionPending() {
    if (s_busy) return true;   // a request is out (ours or the person's), or its answer not yet put into the settings
    int64_t dueAt = s_ownQuestionDueAtMs;
    return dueAt != NO_OWN_QUESTION && Uptime::ms() >= dueAt;
}

void runInTask() {
    Job job;
    {
        std::lock_guard<std::mutex> g(s_lock);
        if (s_job.kind == Kind::None) return;
        job = s_job;
        s_job.kind = Kind::None;
    }
    String answer, why;
    int code = post(job.url, job.body, answer, &why);
    Result r;
    r.kind = job.kind;
    r.http = code;
    if (code == 200) {
        JsonDocument d;
        if (DeserializationError err = deserializeJson(d, answer)) {   // the library's code in the reason (NoMemory is the clock's)
            r.error = "server";
            why = NetHealth::describeAnswer((String(Texts::answerNotReadable) + err.c_str()).c_str(), answer);
        }
        else {
            r.ok = d["ok"] | false;
            r.error = d["error"] | "";
            r.key = d["key"] | "";
            r.email = d["email"] | "";
            r.how = d["how"] | "";
            r.triesLeft = d["triesLeft"] | -1;
            long wait = d["retryAfter"] | 0L;
            if (!r.ok && wait > 0) hold(wait, code);   // the script's own "not before" (Code.gs withWait())
        }
    } else {
        r.error = code > 0 ? "http" : "unreachable";
    }
    DiagnosticLog::record("MAIL", Texts::logEmailServiceAnswer, job.what.c_str(), r.ok ? "ok" : r.error.c_str());
    if (why.length()) DiagnosticLog::record("MAIL", "... %s", why.c_str());   // the request's own facts (2026-12-02)
    std::lock_guard<std::mutex> g(s_lock);
    s_result = r;
    s_haveResult = true;
}

Status status() {
    std::lock_guard<std::mutex> g(s_lock);
    return s_status;
}

String stopped() {
    std::lock_guard<std::mutex> g(s_lock);
    return s_stoppedTo.length() ? stoppedText(s_stoppedTo, s_stoppedHow) : String();
}

}  // namespace UpdateMail
