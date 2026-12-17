// OnlineUpdate - see include/OnlineUpdate.h.
#include "FileTools.h"
#include "OnlineUpdate.h"
#include "Updater.h"
#include "UpdateKeyState.h"
#include "Version.h"
#include "VersionRule.h"
#include "Uptime.h"
#include "NTPManager.h"
#include "WiFiManager.h"
#include "DiagnosticLog.h"
#include "LogLevel.h"
#include "Calendar.h"
#include "Tunables.h"
#include "Texts.h"
#include "Restart.h"
#include "NetHealth.h"
#include "Display.h"
#include "Problems.h"
#include <ArduinoJson.h>
#include <LittleFS.h>
#include <HTTPClient.h>
#include <WiFiClientSecure.h>
#include "ServerWaits.h"
#include <esp_system.h>   // esp_random(): the night's moment
#include <atomic>
#include <mutex>

TUNABLE_SHARED_AS(UPDATE_FEED_REPO, UPDATE_FEED_REPO)   // the manual links to it

namespace {

// === TUNABLES ===
static const int64_t INSTALL_RETRY_GAP_HOURS = 20;   // an automatic install is tried again no sooner than this (one a night)
// (The one version emailed for the phone test changes these in its own commit - checks every
// 5 minutes, installs at once - and the next version sets them back; no switch kept for it:
// the user, 2026-11-15. Its log: Settings > Advanced > Log level Debug for a day - the debug
// lines below.)
const int64_t FIRST_CHECK_AFTER_MS = 3LL * 60 * 1000;          // after a start, once the time is known
TUNABLE_SHARED(FIRST_CHECK_AFTER_MS)
const int64_t CHECK_EVERY_MS       = 24LL * 3600 * 1000;       // then once a day
const int64_t CHECK_RETRY_MS       = 60LL * 60 * 1000;         // a check that failed: again in an hour
// Automatic install (the user, 2026-12-17): each night at a moment drawn anew, AT +- SPREAD minutes after local
// midnight (03:20-03:40 - off the hour, when other scheduled things run), the feed asked once more and then installed:
// the version it answers, else (no answer) the one the day's check found, else nothing. A night that missed its
// moment (no time yet, a restart) still goes until the latest moment + LATE.
const int     AUTO_INSTALL_AT_MINUTES     = 3 * 60 + 30;
TUNABLE_SHARED(AUTO_INSTALL_AT_MINUTES)
const int     AUTO_INSTALL_SPREAD_MINUTES = 10;
TUNABLE_SHARED(AUTO_INSTALL_SPREAD_MINUTES)
const int     AUTO_INSTALL_LATE_MINUTES   = 20;
TUNABLE_SHARED(AUTO_INSTALL_LATE_MINUTES)
static_assert(AUTO_INSTALL_SPREAD_MINUTES > 0 && AUTO_INSTALL_LATE_MINUTES > 0
              && AUTO_INSTALL_AT_MINUTES + AUTO_INSTALL_SPREAD_MINUTES + AUTO_INSTALL_LATE_MINUTES <= 24 * 60
              && AUTO_INSTALL_AT_MINUTES - AUTO_INSTALL_SPREAD_MINUTES >= 0, "the night's window stays inside one day");
const int64_t PROGRESS_EVERY_BYTES = 256 * 1024;               // at log level Debug: a line per this much downloaded
const int64_t RESTART_AFTER_MS     = 3000;                      // installed: restart this long after (the log written)
const char*   USER_AGENT           = "JewishClock";             // GitHub's API needs one
// The feed not there (the user, 2026-11-15): in the log and Settings at once; after this many days
// on the clock's screen too ("Error - see Settings"), so the family can tell whoever maintains it
const long    FEED_MISSING_SCREEN_AFTER_DAYS = 3;
TUNABLE_SHARED(FEED_MISSING_SCREEN_AFTER_DAYS)

std::mutex          s_lock;     // guards the Strings below (main loop, web task, download task)
OnlineUpdate::Status s_status;
String              s_feed;     // the feed to ask (set by loop() from the settings)
String              s_url;      // the newer version's package
size_t              s_size = 0;
// The last install that failed, when (local time) and why - kept in the message while that version is offered,
// and in ONLINE_FAILED_PATH across restarts (2026-12-06, the user: a failure at night, the page opened days later
// - it must still say so; until then a restart forgot it). Gone once this version or a newer one runs.
String              s_failedVersion, s_failedWhy, s_failedAt;
// Settings lists it, with "OK, seen", and the screen says "Error - see Settings" until then (2026-12-06, the user: a
// night install that failed must reach the family on the clock itself) - Problems.h, "install".
std::atomic<bool>   s_failedToWrite{false};   // its file waits for a still screen (loop())
int64_t             s_failedWriteWaitingSinceMs = 0;
bool                s_failedLoaded = false;
std::atomic<bool>   s_checkWanted{false}, s_installWanted{false}, s_busy{false};
std::atomic<bool>   s_nightWanted{false};   // the night's ask-then-install (loop() -> runInTask())
long                s_nightDay = 0;         // the local day the night's moment below was drawn for
int                 s_nightMinute = 0;      // that night's moment, minutes after local midnight
std::atomic<bool>   s_restartWanted{false};
Timer               s_sinceCheck, s_restartTimer;
// The last automatic (night) install try, local seconds since 1970, 0 = none. Kept in NIGHT_TRY_PATH: the install
// restarts the clock - into the new version, or back to this one when its trial fails - and a timer in memory was
// gone then; still in the night's hour, the clock tried again at once (2026-12-06: twice in 40 s on a test clock;
// a release failing its trial would have gone in and back all hour, every night, an email to the owner each time).
std::atomic<int64_t> s_nightTry{0};
bool                s_nightTryLoaded = false;
int64_t             s_nightWriteWaitingSinceMs = 0;   // its record waiting for a still screen since (Uptime::ms()), 0 = not
bool                s_checkFailed = false;
// GitHub asked us to wait (429 / 403 rate limit): no check before - kept across a restart (ServerWaits.h)
const char* const FEED_WAIT_KEY = "feed";
// The local day (since 1970) the feed was first found not there, 0 = it is there (or not asked yet).
// Kept in FEED_MISSING_PATH across restarts; read once by loop(), written only when it changes.
// Settings lists it and counts its occurrences (Problems.h, "feed"); this keeps only the day, for the screen's days.
std::atomic<long>   s_missingSince{0};
bool                s_missingLoaded = false;

void writeMissingFile() {   // "<day>\n" (until 2026-12-06 also "<seen 0/1>\n" - Problems.h keeps that now)
    FileTools::writeTextAtomic(FEED_MISSING_PATH, String(s_missingSince.load()) + "\n");
}

long localDay() {
    time_t t = NTPManager::getLocalEpoch();
    return t > 0 ? (long)(t / 86400) : 0;
}

// The feed's repository not there: what the check says, and Settings' reason (the same words at every check and
// start - a different text would count as another occurrence)
String feedMissingMessage(const String& feed) {
    int cut = feed.indexOf("/releases/");
    return Texts::fill(Texts::answerOnlineUpdateFeedMissing, feed.substring(0, cut > 0 ? cut : feed.length()));
}
String feedMissingReason(const String& feed) { return Texts::fill(Texts::answerOnlineUpdateFeedNotThereProblem, feedMissingMessage(feed)); }

void feedMissing(bool missing, const String& feed = String()) {   // download task, after a check
    long since = s_missingSince.load();
    if (missing) {
        Problems::present(Problems::Kind::Feed, feedMissingReason(feed));   // the same as before: the same occurrence
        if (since) return;
        long today = localDay();
        if (!today) return;
        s_missingSince = today;
        writeMissingFile();
    } else {
        if (since) {
            s_missingSince = 0;
            FileTools::remove(FEED_MISSING_PATH);
            DiagnosticLog::record("OTA", Texts::logUpdateFeedIsThereAgain);
        }
        Problems::gone(Problems::Kind::Feed);   // nothing when it isn't listed as there
    }
}

void setState(const char* st) {
    std::lock_guard<std::mutex> g(s_lock);
    s_status.state = st;
}
void setState(const char* st, const String& msg) {
    std::lock_guard<std::mutex> g(s_lock);
    s_status.state = st;
    s_status.message = msg;
}

// An install that didn't happen: said now, and kept in the message while that version is offered
// (doCheck()) - every way it can fail goes through here (2026-11-20).
String localNow();
void installFailed(const String& version, const String& why) {
    setState("idle", why);
    String at = localNow(), oneLine = why;
    oneLine.replace("\n", " ");   // one line in its file
    {
        std::lock_guard<std::mutex> g(s_lock);
        s_failedVersion = version;
        s_failedWhy = oneLine;
        s_failedAt = at;
        s_status.installsFailed++;
        s_failedToWrite = true;
    }
    // Settings: one more time it didn't install, counted with its reason (Problems.h) - until this version or a
    // newer one runs
    Problems::happened(Problems::Kind::Install, Texts::fill(Texts::answerOnlineUpdateInstallFailedProblem, version, oneLine), true);
}

String localNow() { return NTPManager::localNowText(); }

// The online install's mark as the Updater's owner (Updater::uploadBegin(): one upload at a time)
static const char ONLINE_OWNER = 0;

// The Updater fed straight from the download, a piece at a time - as a file from the page.
class UpdaterSink : public Stream {
public:
    size_t got = 0;
    size_t write(uint8_t c) override { return write(&c, 1); }
    size_t write(const uint8_t* p, size_t n) override {
        Updater::uploadChunk(&ONLINE_OWNER, p, n);
        if ((got + n) / PROGRESS_EVERY_BYTES != got / PROGRESS_EVERY_BYTES)
            LOG_AT(LogLevel::DEBUG, "OTA", Texts::logDownloadedBytes, (unsigned)(got + n));
        got += n;
        return n;
    }
    int available() override { return 0; }
    int read() override { return -1; }
    int peek() override { return -1; }
};

// The feed asked hourly while it fails: one line when it starts, one when it works again (2026-12-02;
// a line per hour before). Download task only.
DiagnosticLog::Streak s_checkStreak;

// One GET of the feed's API (GitHub's JSON); body only for a 200. why: a failed one's reason
// (NetHealth::describeFailure - host, time taken, TLS).
int feedGet(const String& url, String& body, String* why = nullptr) {
    const int64_t startedMs = Uptime::ms();
    WiFiClientSecure tls;
    tls.setInsecure();   // as Hebcal's: the package's signature is what proves it, not the connection
    HTTPClient http;
    http.setUserAgent(USER_AGENT);
    if (url.startsWith("https://")) http.begin(tls, url); else http.begin(url);
    http.addHeader("Accept", "application/vnd.github+json");
    static const char* WAIT_HEADERS[] = { "Retry-After", "X-RateLimit-Remaining", "X-RateLimit-Reset" };
    http.collectHeaders(WAIT_HEADERS, 3);
    int code = http.GET();
    NetHealth::requestEnded(code);   // an answer: the internet is there; none: is it?
    // Asked too often (GitHub: 60 an hour without an account - 429, or 403 with no requests left):
    // its own "come back" obeyed - Retry-After seconds, or the reset moment (2026-11-21, the user:
    // act on what a server answers, always).
    if (code == 429 || (code == 403 && http.header("X-RateLimit-Remaining") == "0")) {
        long waitS = http.header("Retry-After").toInt();
        long reset = http.header("X-RateLimit-Reset").toInt();
        time_t now = NTPManager::getTime();
        if (waitS <= 0 && reset > 0 && now > 0) waitS = reset - (long)now;
        if (waitS <= 0) waitS = (long)(CHECK_RETRY_MS / 1000);
        if (waitS > 24L * 3600) waitS = 24L * 3600;
        ServerWaits::hold(FEED_WAIT_KEY, NetHealth::waitUntilMs(waitS));
        DiagnosticLog::record("OTA", Texts::logServiceAsksClockToWait, "api.github.com", waitS, code);
    }
    char tlsWhy[80] = "";
    if (code <= 0 && url.startsWith("https://") && tls.lastError(tlsWhy, sizeof tlsWhy) == 0) tlsWhy[0] = '\0';
    body = code == 200 ? http.getString() : String();
    http.end();
    if (why && code != 200) *why = NetHealth::describeFailure(code, NetHealth::hostOf(url), Uptime::ms() - startedMs, tlsWhy);
    return code;
}

void noUpdate(const String& msg, bool failed) {
    s_checkFailed = failed;   // failed: again in an hour; else with the daily check
    std::lock_guard<std::mutex> g(s_lock);
    if (s_status.message != msg) DiagnosticLog::record("OTA", Texts::logUpdateCheckResult, msg.c_str());
    s_status.lastCheck = localNow();
    s_status.state = "idle";
    s_status.available = "";
    s_url = "";
    s_status.message = msg;
}

void doCheck() {
    String feed;
    { std::lock_guard<std::mutex> g(s_lock); feed = s_feed; }
    LOG_AT(LogLevel::DEBUG, "OTA", Texts::logAskingUpdateFeedWithRunningVersionAndKey, feed.c_str(), FIRMWARE_VERSION,
           UpdateKeyState::has() ? UpdateKeyState::id().c_str() : "none");
    setState("checking");
    String body, why;
    int code = feedGet(feed, body, &why);
    // GitHub answers releases/latest with 404 both while a repository has no release yet (the real
    // feed, 2026-11-15) and when the repository isn't there - so the repository itself is asked
    // (the feed address without "/releases/..."): there -> nothing published yet; not there -> said
    // (the user, 2026-11-15: the clock asks, not only our tests).
    if (code == 404) {
        int cut = feed.indexOf("/releases/");
        String repoBody;
        int repo = cut > 0 ? feedGet(feed.substring(0, cut), repoBody) : 404;
        LOG_AT(LogLevel::DEBUG, "OTA", Texts::logOnlineUpdateFeedAnswered404, repo);
        if (repo == 200)      { noUpdate(Texts::answerOnlineUpdateFeedHasNoVersionsYet, false); feedMissing(false); }
        else if (repo == 404) { noUpdate(feedMissingMessage(feed), true); feedMissing(true, feed); }
        else                  noUpdate(Texts::fill(Texts::answerOnlineUpdateCouldNotAskForUpdates, repo > 0 ? Texts::fill(Texts::answerOnlineUpdateFeedAnswerCode, String(repo)) : String(Texts::answerOnlineUpdateNoConnection)), true);
        return;
    }
    if (code != 200) {
        s_checkFailed = true;
        setState("idle", Texts::fill(Texts::answerOnlineUpdateCouldNotAskForUpdates, code > 0 ? Texts::fill(Texts::answerOnlineUpdateFeedAnswerCode, String(code)) : String(Texts::answerOnlineUpdateNoConnection)));
        s_checkStreak.fail("OTA", Texts::logOnlineUpdateFeedCheckStreakName, why.c_str());
        return;
    }
    LOG_AT(LogLevel::DEBUG, "OTA", Texts::logOnlineUpdateFeedAnswered, code, (unsigned)body.length());
    JsonDocument filter;
    filter["tag_name"] = true;
    filter["draft"] = true;
    filter["prerelease"] = true;
    filter["assets"][0]["name"] = true;
    filter["assets"][0]["browser_download_url"] = true;
    filter["assets"][0]["size"] = true;
    filter["assets"][0]["state"] = true;
    JsonDocument doc;
    if (deserializeJson(doc, body, DeserializationOption::Filter(filter))) {
        s_checkFailed = true;
        setState("idle", Texts::answerOnlineUpdateFeedAnswerNotReadable);
        String what = NetHealth::describeAnswer("JSON", body);
        DiagnosticLog::record("OTA", Texts::logOnlineUpdateFeedAnswerNotReadable, what.c_str());
        s_checkStreak.fail("OTA", Texts::logOnlineUpdateFeedCheckStreakName, Texts::logUpdateFeedAnswerNotReadable);
        return;
    }
    s_checkStreak.ok("OTA", Texts::logOnlineUpdateFeedCheckStreakName);
    String tag = doc["tag_name"] | "";
    if (tag.startsWith("v")) tag.remove(0, 1);
    // Only a package that is completely there (the user, 2026-11-15: "just new is not enough"):
    // a published release (not a draft, not a pre-release) whose package GitHub has finished
    // receiving ("uploaded" - while it still arrives it is "starter"/"open") and whose size it
    // knows. The release script also publishes only after the package is up and read back
    // (github_release.py), and the download must bring exactly that many bytes (doInstall()).
    // A half file that got through anyway would still fail the package's own end mark and
    // signature (Updater) - this keeps it from being tried at all.
    String url;
    size_t size = 0;
    const char* notReady = nullptr;
    if (doc["draft"] | false) notReady = Texts::answerOnlineUpdateReleaseIsDraft;
    else if (doc["prerelease"] | false) notReady = Texts::logUpdateFeedReleaseIsPreRelease;
    for (JsonObject a : doc["assets"].as<JsonArray>()) {
        String name = a["name"] | "";
        if (!name.endsWith(".jcupdate")) continue;
        String st = a["state"] | "uploaded";   // feeds other than GitHub's may leave it out
        size_t sz = a["size"] | 0;
        LOG_AT(LogLevel::DEBUG, "OTA", Texts::logUpdateFeedReleasePackageDetails, tag.c_str(), name.c_str(), (unsigned)sz, st.c_str());
        if (st != "uploaded") { if (!notReady) notReady = Texts::answerOnlineUpdatePackageStillBeingUploaded; continue; }
        if (sz == 0) { if (!notReady) notReady = Texts::answerOnlineUpdatePackageUnknownSize; continue; }
        url = a["browser_download_url"] | "";
        size = sz;
        break;
    }
    if (notReady) {
        url = "";
        DiagnosticLog::record("OTA", Texts::logOnlineUpdateNotTakenYet, tag.c_str(), notReady);
    }
    s_checkFailed = false;
    feedMissing(false);   // it answered
    std::lock_guard<std::mutex> g(s_lock);
    s_status.lastCheck = localNow();
    s_status.state = "idle";
    if (tag.length() && url.length() && OnlineUpdate::newer(tag, FIRMWARE_VERSION)) {
        if (s_status.available != tag) DiagnosticLog::record("OTA", Texts::logUpdateAvailableWhileRunning, tag.c_str(), FIRMWARE_VERSION);
        s_status.available = tag;
        s_url = url;
        s_size = size;
        s_status.message = Texts::fill(Texts::answerOnlineUpdateVersionAvailable, tag);
        // the last try of this same version failed: still said - a check right after (the first
        // scheduled one, 3 min after a start) replaced the reason before anyone saw it (2026-11-20)
        if (s_failedVersion == tag && s_failedWhy.length()) s_status.message += Texts::fill(Texts::answerOnlineUpdateLastTryFailedSuffix, s_failedAt, s_failedWhy);
    } else {
        s_status.available = "";
        s_url = "";
        s_status.message = notReady && tag.length() && OnlineUpdate::newer(tag, FIRMWARE_VERSION)
                         ? Texts::fill(Texts::answerOnlineUpdateVersionNotReadyYet, tag, String(notReady))
                         : tag.length() ? Texts::fill(Texts::answerOnlineUpdateUpToDate, tag) : String(Texts::answerOnlineUpdateFeedHasNoVersionsYetShort);
    }
}

void doInstall() {
    String url, version;
    size_t size;
    { std::lock_guard<std::mutex> g(s_lock); url = s_url; version = s_status.available; size = s_size; }
    if (!url.length()) return;
    LOG_AT(LogLevel::DEBUG, "OTA", Texts::logUpdateDownloadStartedExpectedBytes, version.c_str(), url.c_str(), (unsigned)size);
    if (Updater::uploadInProgress()) { installFailed(version, Texts::answerOnlineUpdateBeingInstalledFromPage); return; }
    setState("downloading", Texts::fill(Texts::answerOnlineUpdateDownloadingVersion, version));
    DiagnosticLog::record("OTA", Texts::logOnlineUpdateDownloading, version.c_str());
    WiFiClientSecure tls;
    tls.setInsecure();
    HTTPClient http;
    http.setUserAgent(USER_AGENT);
    http.setFollowRedirects(HTTPC_FORCE_FOLLOW_REDIRECTS);   // GitHub's download links redirect to its file store
    if (url.startsWith("https://")) http.begin(tls, url); else http.begin(url);
    http.addHeader("Accept", "application/octet-stream");
    const int64_t startedMs = Uptime::ms();
    int code = http.GET();
    NetHealth::requestEnded(code);   // an answer: the internet is there; none: is it?
    if (code != 200) {
        char tlsWhy[80] = "";
        if (code <= 0 && url.startsWith("https://") && tls.lastError(tlsWhy, sizeof tlsWhy) == 0) tlsWhy[0] = '\0';
        http.end();
        installFailed(version, Texts::fill(Texts::answerOnlineUpdateDownloadFailed, code > 0 ? Texts::fill(Texts::answerOnlineUpdateFeedAnswerCode, String(code)) : String(Texts::answerOnlineUpdateNoConnection)));
        DiagnosticLog::record("OTA", Texts::logUpdateDownloadFailed, NetHealth::describeFailure(code, NetHealth::hostOf(url), Uptime::ms() - startedMs, tlsWhy).c_str());
        return;
    }
    LOG_AT(LogLevel::DEBUG, "OTA", Texts::logOnlineUpdateDownloadAnswered, code, http.getSize());
    // its turn, taken as it begins (the check above only saves the download): one from the page meanwhile - not installed
    if (!Updater::uploadBegin(&ONLINE_OWNER, Texts::logOnlineWordPrefix + version, size)) { http.end(); installFailed(version, Texts::answerOnlineUpdateBeingInstalledFromPage); return; }
    UpdaterSink sink;
    int got = http.writeToStream(&sink);
    http.end();
    setState("installing");
    LOG_AT(LogLevel::DEBUG, "OTA", Texts::logUpdateDownloadEndedWithBytes, got, (unsigned)sink.got, (unsigned)size);
    // Still the one being received? A download that stalled past UPLOAD_STALLED_MS lost its turn - maybe to one from
    // the page: what it handed over was ignored, and ending or aborting now would act on that other one (2026-12-13,
    // the proxy audit: judged by its own byte count, as the page's request asks too).
    if (const char* why = Updater::uploadEndedEarly(&ONLINE_OWNER)) {
        installFailed(version, Texts::fill(Texts::answerUpdateFailedWithReason, why));
        DiagnosticLog::record("OTA", Texts::logOnlineUpdateNotInstalledWithDownloadDetails,
                              version.c_str(), why, got > 0 ? "complete" : HTTPClient::errorToString(got).c_str(),
                              (unsigned)sink.got, (unsigned)size, DiagnosticLog::duration(Uptime::ms() - startedMs).c_str(), (int)WiFi.RSSI());
        return;
    }
    // Exactly the size the feed named - a shorter or longer file is not the one that was put up
    if (got > 0 && sink.got != size) {
        Updater::uploadAbort(Texts::fill(Texts::answerOnlineUpdateDownloadWrongSize, String((unsigned)sink.got), String((unsigned)size)));
    }
    bool ok = got > 0 && Updater::uploadEnd();
    if (!ok) {
        String why = got > 0 ? Updater::uploadMessage() : String(Texts::answerOnlineUpdateDownloadBrokeOff);
        if (got <= 0) Updater::uploadAbort(Texts::answerOnlineUpdateDownloadBrokeOff);
        installFailed(version, why);
        // the facts with it: where the download stood, how long it ran, the signal (a break-off)
        DiagnosticLog::record("OTA", Texts::logOnlineUpdateNotInstalledWithDownloadDetails,
                              version.c_str(), why.c_str(), got > 0 ? "complete" : HTTPClient::errorToString(got).c_str(),
                              (unsigned)sink.got, (unsigned)size, DiagnosticLog::duration(Uptime::ms() - startedMs).c_str(), (int)WiFi.RSSI());
        return;
    }
    setState("restarting", Texts::fill(Texts::answerOnlineUpdateVersionInstalledRestarting, version));
    s_restartWanted = true;
}

}  // namespace

namespace OnlineUpdate {

void writeWaiting() {
    if (!s_failedToWrite) return;
    WritesUnderWay::Writing writing;   // s_failedToWrite is cleared below, before the file is written
    s_failedWriteWaitingSinceMs = 0;
    s_failedToWrite = false;
    String text;
    { std::lock_guard<std::mutex> g(s_lock); text = s_failedVersion + "\n" + s_failedAt + "\n" + s_failedWhy + "\n"; }   // "seen": Problems.h
    FileTools::writeTextAtomic(ONLINE_FAILED_PATH, text);   // failed: logged by it; said until a restart
}

bool writeIsWaiting() { return s_failedToWrite; }

bool newer(const String& candidate, const String& running) { return VersionRule::newer(candidate, running); }

void checkNow()   { s_checkWanted = true; Calendar::wakeTask(); }

long feedHoldS() {
    int64_t left = ServerWaits::untilMs(FEED_WAIT_KEY) - Uptime::ms();
    return left > 0 ? (long)((left + 999) / 1000) : 0;
}

long feedMissingSince() { return s_missingSince.load(); }

bool feedMissingOnScreen() {   // the module's own rule; "seen" is Problems.h's
    long since = s_missingSince.load(), today = localDay();
    return since && today && today - since >= FEED_MISSING_SCREEN_AFTER_DAYS;
}

void useFeed(const char* feed) {
    std::lock_guard<std::mutex> g(s_lock);
    s_feed = feed && feed[0] ? String(feed) : String(UPDATE_FEED_URL);
}
void installNow() { s_installWanted = true; Calendar::wakeTask(); }

void runInTask() {
    if (s_busy.exchange(true)) return;
    // Each at DEBUG while it runs (Updater::debugFocus - the A -> B -> C phone test only)
    // A check while the feed asked us to wait: not asked (the route refuses it first - this is the safety net)
    const bool night = s_nightWanted.exchange(false);
    if ((s_checkWanted.exchange(false) || night) && !feedHoldS()) {
        // quietly: its own debug lines say where it starts and ends (a line pair per check filled the log)
        Updater::debugFocus(Logging::FOCUS_UPDATE_CHECK, true, nullptr);
        doCheck();
        Updater::debugFocus(Logging::FOCUS_UPDATE_CHECK, false, nullptr);
    }
    if (night) {
        // What the clock knows now: the feed's answer just given (a newer version, or none - then nothing), or, the
        // feed not answering (or asking us to wait), the version the day's check found (doCheck() keeps it then)
        String known;
        { std::lock_guard<std::mutex> g(s_lock); if (s_url.length()) known = s_status.available; }
        if (known.length()) {
            DiagnosticLog::record("OTA", Texts::logOnlineUpdateAutomaticAtNight);
            s_installWanted = true;
        } else {   // one line a night: the log shows the night's check happened
            DiagnosticLog::record("OTA", Texts::logOnlineUpdateNightNothingToInstall);
        }
    }
    if (s_installWanted.exchange(false)) {
        Updater::debugFocus(Logging::FOCUS_UPDATE_DOWNLOAD, true, Texts::logDebugReasonDownloadingUpdate);
        doInstall();
        Updater::debugFocus(Logging::FOCUS_UPDATE_DOWNLOAD, false, Texts::logDebugReasonDownloadOver);
    }
    s_busy = false;
}

void loop(const AppConfig& cfg) {
    static Timer every;
    if (every.running() && !every.passed(1000)) return;
    every.start();
    if (!s_missingLoaded) {   // once: the day the feed was first found not there, from before a restart
        s_missingLoaded = true;
        File f = LittleFS.open(FEED_MISSING_PATH, "r");
        if (f) {
            long d = f.readStringUntil('\n').toInt();
            bool seen = f.readStringUntil('\n').toInt() == 1;   // a version before 2026-12-06 kept "seen" here
            f.close();
            if (d > 0) {
                s_missingSince = d;
                Problems::carriedOver(Problems::Kind::Feed, feedMissingReason(cfg.updateFeed[0] ? String(cfg.updateFeed) : String(UPDATE_FEED_URL)), seen, true);
            }
        }
    }
    if (!s_failedLoaded) {   // once: an install that failed before a restart ("<version>\n<when>\n<why>\n<seen 0/1>\n")
        s_failedLoaded = true;
        File f = LittleFS.open(ONLINE_FAILED_PATH, "r");
        if (f) {
            String v = f.readStringUntil('\n'), at = f.readStringUntil('\n'), why = f.readStringUntil('\n');
            bool seen = f.readStringUntil('\n').toInt() == 1;   // a version before 2026-12-06 kept "seen" here
            f.close();
            if (!v.length() || !OnlineUpdate::newer(v, FIRMWARE_VERSION)) {
                FileTools::remove(ONLINE_FAILED_PATH);   // that version (or a newer one) runs now: put right
                Problems::gone(Problems::Kind::Install);
            } else {
                {
                    std::lock_guard<std::mutex> g(s_lock);
                    if (!s_failedVersion.length()) { s_failedVersion = v; s_failedAt = at; s_failedWhy = why; }
                }
                Problems::carriedOver(Problems::Kind::Install, Texts::fill(Texts::answerOnlineUpdateInstallFailedProblem, v, why), seen, true);
            }
        }
    }
    if (s_failedToWrite) {   // a write the clock does by itself: on a still screen (Display.h goodMomentToWrite)
        if (!s_failedWriteWaitingSinceMs) s_failedWriteWaitingSinceMs = Uptime::ms();
        if (DisplayManager::goodMomentToWrite(s_failedWriteWaitingSinceMs)) writeWaiting();
    }
    {
        std::lock_guard<std::mutex> g(s_lock);
        s_feed = cfg.updateFeed[0] ? String(cfg.updateFeed) : String(UPDATE_FEED_URL);
    }
    if (s_restartWanted) {
        if (!s_restartTimer.running()) s_restartTimer.start();
        if (s_restartTimer.passed(RESTART_AFTER_MS)) Restart::now(Texts::logRestartReasonOnlineUpdateDownloaded);
        return;
    }
    if (!NTPManager::isSynced() || WiFiManager::offlineForMs() > 0) return;
    if (Uptime::ms() < ServerWaits::untilMs(FEED_WAIT_KEY)) return;   // the feed asked us to wait (feedGet())
    // The check: a while after a start, then daily; a failed one again in an hour.
    int64_t due = !s_sinceCheck.running() ? FIRST_CHECK_AFTER_MS : s_checkFailed ? CHECK_RETRY_MS : CHECK_EVERY_MS;
    static Timer sinceStart;
    if (!sinceStart.running()) sinceStart.start();
    if ((!s_sinceCheck.running() && sinceStart.passed(due)) || (s_sinceCheck.running() && s_sinceCheck.passed(due))) {
        s_sinceCheck.start();
        checkNow();
    }
    // Automatic, at night: the feed asked once more at the night's moment, then installed what the clock knows
    // (runInTask()) - at most one try a night, never without a key (it would go in unchecked: only by the user's own
    // Install, after the warning).
    if (!cfg.autoUpdate || !UpdateKeyState::has()) return;
    time_t t = NTPManager::getLocalEpoch();
    if (t <= 0) return;
    const long day = (long)(t / 86400);
    if (day != s_nightDay) {   // a new day: its night's moment drawn (esp_random - the chip's own random source)
        s_nightDay = day;
        s_nightMinute = AUTO_INSTALL_AT_MINUTES - AUTO_INSTALL_SPREAD_MINUTES
                      + (int)(esp_random() % (uint32_t)(2 * AUTO_INSTALL_SPREAD_MINUTES + 1));
        LOG_AT(LogLevel::DEBUG, "OTA", Texts::logOnlineUpdateNightMoment, s_nightMinute / 60, s_nightMinute % 60);
    }
    const int minute = (int)((t % 86400) / 60);
    if (minute < s_nightMinute || minute >= AUTO_INSTALL_AT_MINUTES + AUTO_INSTALL_SPREAD_MINUTES + AUTO_INSTALL_LATE_MINUTES) return;
    if (!s_nightTryLoaded) {
        s_nightTryLoaded = true;
        File f = LittleFS.open(NIGHT_TRY_PATH, "r");
        if (f) { s_nightTry = strtoll(f.readStringUntil('\n').c_str(), nullptr, 10); f.close(); }
    }
    // a try no sooner than INSTALL_RETRY_GAP_HOURS after the last one - unless the clock's time went back past it
    int64_t last = s_nightTry.load();
    if (last > 0 && t >= last && t - last < INSTALL_RETRY_GAP_HOURS * 3600) return;
    // a write the clock does by itself: on a still screen (Display.h goodMomentToWrite)
    if (!s_nightWriteWaitingSinceMs) s_nightWriteWaitingSinceMs = Uptime::ms();
    if (!DisplayManager::goodMomentToWrite(s_nightWriteWaitingSinceMs)) return;
    s_nightWriteWaitingSinceMs = 0;
    s_nightTry = t;
    char stamp[24];
    snprintf(stamp, sizeof(stamp), "%lld\n", (long long)t);
    String why;
    if (!FileTools::writeTextAtomic(NIGHT_TRY_PATH, stamp, &why)) {
        // not kept = after the install's restart it would be tried again: not tried (again next night)
        DiagnosticLog::record("OTA", Texts::logOnlineUpdateNightTryNotSaved, why.c_str());
        return;
    }
    s_nightWanted = true;   // ask the feed, then install what is known (runInTask() logs which)
    Calendar::wakeTask();
}

Status status() {
    std::lock_guard<std::mutex> g(s_lock);
    return s_status;
}

}  // namespace OnlineUpdate
