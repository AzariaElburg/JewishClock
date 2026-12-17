// Access: the page password and the screen code (see include/Access.h).
#include "Access.h"

#include <ArduinoJson.h>
#include <ESPAsyncWebServer.h>
#include <Preferences.h>
#include <esp_system.h>
#include <atomic>
#include <mutex>

#include "Config.h"
#include "DiagnosticLog.h"
#include "WebUI.h"   // WebUI::logRefusal
#include "Storage.h"
#include "StringTools.h"
#include "Texts.h"
#include "Tunables.h"
#include "UpdateSignature.h"
#include "Uptime.h"
#include "WiFiManager.h"

// === TUNABLES ===
static const long          LOGIN_COOKIE_LIFETIME_DAYS = 400;   // how long a login cookie stays good
static const unsigned long SCREEN_CODE_VALUES_COUNT   = 1000000UL;   // the screen code is one of this many (six digits)
// Wrong passwords: this many free, then a wait before the next try - doubling to at most LOGIN_WAIT_MAX_MS
// (all browsers together: guessing from several at once gains nothing). A right one ends it.
static const int     LOGIN_FREE_TRIES    = 5;
static const int64_t LOGIN_WAIT_FIRST_MS = 5000;
static const int64_t LOGIN_WAIT_MAX_MS   = 5LL * 60 * 1000;
TUNABLE_SHARED(LOGIN_FREE_TRIES)
TUNABLE_SHARED(LOGIN_WAIT_FIRST_MS)
// The screen code: shown this long, this many wrong tries, a new one at most this often - the gap doubling
// after every code not typed in right (to SCREEN_CODE_GAP_MAX_MS; a right one starts it again): guessing
// codes one after another gets 3 tries an hour, not 9 a minute (2026-11-28, from the attack review).
static const int64_t SCREEN_CODE_SHOW_MS  = 2LL * 60 * 1000;
static const int     SCREEN_CODE_TRIES    = 3;
static const int64_t SCREEN_CODE_GAP_MS   = 20000;
static const int64_t SCREEN_CODE_GAP_MAX_MS = 60LL * 60 * 1000;
TUNABLE_SHARED(SCREEN_CODE_SHOW_MS)
TUNABLE_SHARED(SCREEN_CODE_TRIES)
TUNABLE_SHARED(SCREEN_CODE_GAP_MS)
// A right screen code lets that browser do the guarded actions this long
static const int64_t SCREEN_OK_MS = 10LL * 60 * 1000;
TUNABLE_SHARED(SCREEN_OK_MS)
// An own password's hash: PBKDF2-HMAC-SHA256 with this many rounds (a stolen backup's hash is slow to guess)
static const int PASSWORD_HASH_ROUNDS = 4000;

static const char* const NVS_KEY = "accessKey";
static const char* const COOKIE_LOGIN = "jc_login";
static const char* const COOKIE_SCREEN = "jc_screen";

namespace {

AppConfig* s_cfg = nullptr;
uint8_t s_key[32];                 // signs the cookies (the chip's NVS; random once)
uint8_t s_boot[8];                 // this start's: a screen cookie is good until a restart at most
std::mutex s_lock;                 // the counters and the code below
int s_wrong = 0;                   // wrong passwords in a row
Timer s_loginWait;                 // running: no try before it ends
int64_t s_loginWaitMs = 0;
String s_code, s_codePurpose;      // the code on the screen ("" = none)
Timer s_codeShown, s_codeGap;
int64_t s_codeGapMs = SCREEN_CODE_GAP_MS;   // the wait before the next code (doubles while codes go unused)
int s_codeTries = 0;

// ── HMAC-SHA256 / PBKDF2 on the clock's own SHA-256 (UpdateSignature.h: mbedtls / the PC's) ──
void hmac(const uint8_t* key, size_t keyLen, const uint8_t* msg, size_t len, uint8_t out[32]) {
    uint8_t k[64] = {0};
    if (keyLen > 64) { UpdateSignature::Sha256 h; h.add(key, keyLen); h.finish(k); }
    else memcpy(k, key, keyLen);
    uint8_t pad[64];
    UpdateSignature::Sha256 in, outer;
    for (int i = 0; i < 64; i++) pad[i] = k[i] ^ 0x36;
    in.add(pad, 64); in.add(msg, len);
    uint8_t inner[32]; in.finish(inner);
    for (int i = 0; i < 64; i++) pad[i] = k[i] ^ 0x5c;
    outer.add(pad, 64); outer.add(inner, 32); outer.finish(out);
}

String hex(const uint8_t* p, size_t n) {
    String s;
    char b[3];
    for (size_t i = 0; i < n; i++) { snprintf(b, sizeof(b), "%02x", p[i]); s += b; }
    return s;
}

String sign(const String& what) {   // the clock's own signature of `what` (hex, 32 characters)
    uint8_t mac[32];
    hmac(s_key, sizeof(s_key), (const uint8_t*)what.c_str(), what.length(), mac);
    return hex(mac, 16);
}

// A code gone without being typed in right (wrong tries used up, or shown to its end): the next one waits
// twice as long, from now (s_lock held).
void codeNotUsed() {
    s_codeGapMs = s_codeGapMs * 2 > SCREEN_CODE_GAP_MAX_MS ? SCREEN_CODE_GAP_MAX_MS : s_codeGapMs * 2;
    s_codeGap.start();
}

bool sameText(const String& a, const String& b) {   // in the same time whatever matches (no timing hint)
    if (a.length() != b.length()) return false;
    uint8_t d = 0;
    for (size_t i = 0; i < a.length(); i++) d |= (uint8_t)a[i] ^ (uint8_t)b[i];
    return d == 0;
}

String pbkdf2(const String& password, const String& saltHex) {   // one block (32 bytes), hex
    uint8_t salt[20];
    size_t n = saltHex.length() / 2;
    if (n > 16) n = 16;
    for (size_t i = 0; i < n; i++) salt[i] = (uint8_t)strtoul(saltHex.substring(2 * i, 2 * i + 2).c_str(), nullptr, 16);
    salt[n] = 0; salt[n + 1] = 0; salt[n + 2] = 0; salt[n + 3] = 1;   // block 1
    const uint8_t* pw = (const uint8_t*)password.c_str();
    uint8_t u[32], t[32];
    hmac(pw, password.length(), salt, n + 4, u);
    memcpy(t, u, 32);
    for (int r = 1; r < PASSWORD_HASH_ROUNDS; r++) {
        hmac(pw, password.length(), u, 32, u);
        for (int i = 0; i < 32; i++) t[i] ^= u[i];
    }
    return hex(t, 32);
}

// What a login proves: this password setting. Its change voids every login.
String lockId() {
    if (!s_cfg) return "";
    if (s_cfg->pageLock == PAGE_LOCK_AP) return "ap|" + sign(String("ap|") + WiFiManager::apPassword());
    if (s_cfg->pageLock == PAGE_LOCK_OWN) return String("own|") + s_cfg->pagePwHash;
    return "";
}

String cookie(AsyncWebServerRequest* req, const char* name) {
    const AsyncWebHeader* h = req->getHeader("Cookie");
    if (!h) return "";
    String all = h->value(), want = String(name) + "=";
    int from = 0;
    while (from < (int)all.length()) {
        int end = all.indexOf(';', from);
        if (end < 0) end = all.length();
        String part = all.substring(from, end);
        part.trim();
        if (part.startsWith(want)) return part.substring(want.length());
        from = end + 1;
    }
    return "";
}

bool loggedIn(AsyncWebServerRequest* req) {
    String c = cookie(req, COOKIE_LOGIN);
    return c.length() && sameText(c, sign("login|" + lockId()));
}

bool screenOk(AsyncWebServerRequest* req) {   // "<uptime s>.<signature>", good SCREEN_OK_MS, this start only
    String c = cookie(req, COOKIE_SCREEN);
    int dot = c.indexOf('.');
    if (dot < 1) return false;
    String at = c.substring(0, dot);
    if (!sameText(c.substring(dot + 1), sign("screen|" + hex(s_boot, sizeof(s_boot)) + "|" + at))) return false;
    int64_t t = (int64_t)strtoll(at.c_str(), nullptr, 10) * 1000;
    return Uptime::ms() >= t && Uptime::ms() - t < SCREEN_OK_MS;
}

void setCookie(AsyncWebServerResponse* res, const char* name, const String& value, long maxAgeS) {
    res->addHeader("Set-Cookie", String(name) + "=" + value + "; Path=/; HttpOnly; SameSite=Strict; Max-Age=" + String(maxAgeS), false);
}

}  // namespace

namespace Access {

void begin(AppConfig* cfg) {
    s_cfg = cfg;
    esp_fill_random(s_boot, sizeof(s_boot));
    Preferences nvs;
    String k;
    if (nvs.begin(CLOCK_NVS_NAMESPACE, false)) {
        k = nvs.getString(NVS_KEY, "");
        if (k.length() != 64) {
            uint8_t r[32];
            esp_fill_random(r, sizeof(r));
            k = hex(r, sizeof(r));
            if (nvs.putString(NVS_KEY, k) != k.length()) k = "";
        }
        nvs.end();
    }
    if (k.length() == 64) {
        for (int i = 0; i < 32; i++) s_key[i] = (uint8_t)strtoul(k.substring(2 * i, 2 * i + 2).c_str(), nullptr, 16);
    } else {   // NVS unusable: a key for this start only - logins last until a restart
        esp_fill_random(s_key, sizeof(s_key));
        DiagnosticLog::record("ACCESS", Texts::logLoginsLastUntilRestartNoKeyInChipStorage);
    }
}

bool passwordOn() { return s_cfg && (s_cfg->pageLock == PAGE_LOCK_AP || s_cfg->pageLock == PAGE_LOCK_OWN); }
bool screenCodeOn() { return s_cfg && s_cfg->screenCode; }

bool allowed(AsyncWebServerRequest* req, Need need) {
    if (need == Need::Open) return true;
    if (passwordOn() && !loggedIn(req)) return false;
    if (need == Need::Screen && screenCodeOn() && !screenOk(req)) return false;
    return true;
}

void refuse(AsyncWebServerRequest* req, Need need) {
    bool login = passwordOn() && !loggedIn(req);
    if (login && req->method() == HTTP_GET && !req->url().startsWith("/api/")) {   // a page: the login page, then back
        req->redirect("/login");
        return;
    }
    AsyncWebServerResponse* res = req->beginResponse(401, "text/plain; charset=utf-8",
                                                     login ? Texts::answerAccessLoginNeeded : Texts::answerAccessScreenCodeNeeded);
    WebUI::logRefusal(req, 401, login ? Texts::answerNotLoggedIn : Texts::answerNoScreenCode);
    res->addHeader("X-Access", login ? "login" : "screen-code");
    res->addHeader("Cache-Control", "no-store");
    req->send(res);
}

String login(const String& password, int& waitS, bool& untried) {
    waitS = 0;
    untried = false;
    if (!passwordOn()) return "";
    auto waiting = [&]() {   // under s_lock
        if (!s_loginWait.running() || s_loginWait.passed(s_loginWaitMs)) return false;
        untried = true;
        waitS = (int)((s_loginWaitMs - s_loginWait.elapsedMs() + 999) / 1000);
        return true;
    };
    {
        std::lock_guard<std::mutex> g(s_lock);
        if (waiting()) return Texts::fill(Texts::answerAccessTooManyWrongPasswordsTryAgainIn, String(waitS));
    }
    // The check itself outside s_lock: the main loop asks for the screen code under it every pass, and
    // PBKDF2 takes a while (2026-12-11, a code review: a login stalled the screen for its length).
    bool right;
    if (s_cfg->pageLock == PAGE_LOCK_AP) right = sameText(password, WiFiManager::apPassword());
    else right = sameText(pbkdf2(password, s_cfg->pagePwSalt), s_cfg->pagePwHash);
    int wrongNow;
    {
        std::lock_guard<std::mutex> g(s_lock);
        if (waiting()) return Texts::fill(Texts::answerAccessTooManyWrongPasswordsTryAgainIn, String(waitS));   // another guess got there first
        if (right) {
            s_wrong = 0;
            s_loginWait.stop();
            return "";
        }
        if (++s_wrong >= LOGIN_FREE_TRIES) {
            s_loginWaitMs = s_wrong == LOGIN_FREE_TRIES ? LOGIN_WAIT_FIRST_MS : s_loginWaitMs * 2;
            if (s_loginWaitMs > LOGIN_WAIT_MAX_MS) s_loginWaitMs = LOGIN_WAIT_MAX_MS;
            s_loginWait.start();
            waitS = (int)((s_loginWaitMs + 999) / 1000);
        }
        wrongNow = s_wrong;
    }
    DiagnosticLog::record("ACCESS", Texts::logWrongPagePasswordInARow, wrongNow);
    return waitS ? Texts::fill(Texts::answerAccessWrongPasswordTryAgainIn, String(waitS)) : String(Texts::answerAccessWrongPassword);
}

void addLoginCookie(AsyncWebServerResponse* res) { setCookie(res, COOKIE_LOGIN, sign("login|" + lockId()), LOGIN_COOKIE_LIFETIME_DAYS * 86400); }
void addLogoutCookie(AsyncWebServerResponse* res) {
    setCookie(res, COOKIE_LOGIN, "", 0);
    setCookie(res, COOKIE_SCREEN, "", 0);
}

String showCode(const String& purpose, int& waitS) {
    waitS = 0;
    if (purpose != "recover" && purpose != "screen") return Texts::answerAccessRequestNotUnderstood;
    if (purpose == "recover" && !passwordOn()) return "";   // nothing to recover
    std::lock_guard<std::mutex> g(s_lock);
    if (s_code.length() && !s_codeShown.passed(SCREEN_CODE_SHOW_MS) && s_codePurpose == purpose)
        return "";   // the one on the screen is still good: that one (a second ask never replaces it)
    if (s_codeGap.running() && !s_codeGap.passed(s_codeGapMs)) {
        waitS = (int)((s_codeGapMs - s_codeGap.elapsedMs() + 999) / 1000);
        return Texts::fill(Texts::answerAccessNewCodeIn, String(waitS));
    }
    char c[7];
    snprintf(c, sizeof(c), "%06lu", (unsigned long)(esp_random() % SCREEN_CODE_VALUES_COUNT));
    s_code = c;
    s_codePurpose = purpose;
    s_codeTries = 0;
    s_codeShown.start();
    s_codeGap.start();
    DiagnosticLog::record("ACCESS", Texts::logCodeShownOnScreen, purpose.c_str());
    return "";
}

String checkCode(const String& code, AsyncWebServerResponse* res) {
    String purpose;
    {
        std::lock_guard<std::mutex> g(s_lock);
        if (!s_code.length()) return Texts::answerAccessNoCodeShownAskForNew;
        if (s_codeShown.passed(SCREEN_CODE_SHOW_MS)) { s_code = ""; codeNotUsed(); return Texts::answerAccessNoCodeShownAskForNew; }
        String typed = code;
        typed.trim();
        if (!sameText(typed, s_code)) {
            if (++s_codeTries >= SCREEN_CODE_TRIES) { s_code = ""; codeNotUsed(); }
            DiagnosticLog::record("ACCESS", Texts::logWrongScreenCode, s_codeTries);
            return s_code.length() ? Texts::fill(Texts::answerAccessWrongCodeTriesLeft, String(SCREEN_CODE_TRIES - s_codeTries))
                                   : String(Texts::answerAccessNoCodeShownAskForNew);
        }
        purpose = s_codePurpose;
        s_code = "";
        s_codeGapMs = SCREEN_CODE_GAP_MS;   // typed in right: the next code as soon as ever
    }
    if (purpose == "recover") {
        String failed = Storage::changeAndSave(*s_cfg, [](AppConfig& c) {   // not saved: the password stays on
            c.pageLock = PAGE_LOCK_OFF;
            c.pagePwHash[0] = c.pagePwSalt[0] = '\0';
        });
        if (failed.length()) return failed;
        DiagnosticLog::record("ACCESS", Texts::logPagePasswordTurnedOffWithScreenCode);
        return "";   // only that: the guarded actions need a code of their own
    }
    String at = String((long long)(Uptime::ms() / 1000));
    setCookie(res, COOKIE_SCREEN, at + "." + sign("screen|" + hex(s_boot, sizeof(s_boot)) + "|" + at), SCREEN_OK_MS / 1000);
    return "";
}

String codeOnScreen() {
    std::lock_guard<std::mutex> g(s_lock);
    if (!s_code.length()) return "";
    if (s_codeShown.passed(SCREEN_CODE_SHOW_MS)) { s_code = ""; codeNotUsed(); return ""; }
    return Texts::fill(Texts::screenAccessCode, s_code.substring(0, 3) + " " + s_code.substring(3));
}

// Saved, or put back as it was (Storage::changeAndSave(), 2026-12-02 - it used to stay in effect
// unsaved, said "storage full" whatever went wrong, and came back the other way after a restart).
String setPassword(const String& mode, const String& password) {
    String saltHex, hash;   // worked out before the settings lock (PBKDF2 takes a while)
    uint8_t lock;
    if (mode == "off") {
        lock = PAGE_LOCK_OFF;
    } else if (mode == "ap") {
        lock = PAGE_LOCK_AP;
    } else if (mode == "own") {
        int n = 0;   // letters, not bytes
        for (size_t i = 0; i < password.length(); i++) n += ((uint8_t)password[i] & 0xC0) != 0x80;
        if (n < PAGE_PASSWORD_MIN_CHARS || n > PAGE_PASSWORD_MAX_CHARS)
            return Texts::fill(Texts::answerAccessPagePasswordLength, String(PAGE_PASSWORD_MIN_CHARS), String(PAGE_PASSWORD_MAX_CHARS));
        uint8_t salt[16];
        esp_fill_random(salt, sizeof(salt));
        saltHex = hex(salt, sizeof(salt));
        hash = pbkdf2(password, saltHex);
        lock = PAGE_LOCK_OWN;
    } else {
        return Texts::answerAccessRequestNotUnderstood;
    }
    String failed = Storage::changeAndSave(*s_cfg, [&](AppConfig& c) {
        c.pageLock = lock;
        StringTools::utf8Copy(c.pagePwSalt, saltHex.c_str());   // "" unless "own"
        StringTools::utf8Copy(c.pagePwHash, hash.c_str());
    });
    if (failed.length()) return failed;
    { std::lock_guard<std::mutex> g(s_lock); s_wrong = 0; s_loginWait.stop(); }
    DiagnosticLog::record("ACCESS", Texts::logPagePasswordState, mode.c_str());
    return "";
}

String setScreenCode(bool on) {
    String failed = Storage::changeAndSave(*s_cfg, [&](AppConfig& c) { c.screenCode = on; });
    if (failed.length()) return failed;
    DiagnosticLog::record("ACCESS", Texts::logScreenCodeState, on ? "on" : "off");
    return "";
}

void stateJson(JsonObject o, AsyncWebServerRequest* req) {
    o["lock"] = !s_cfg ? "off" : s_cfg->pageLock == PAGE_LOCK_AP ? "ap" : s_cfg->pageLock == PAGE_LOCK_OWN ? "own" : "off";
    o["screenCode"] = screenCodeOn();
    o["loggedIn"] = !passwordOn() || loggedIn(req);
    o["screenOk"] = !screenCodeOn() || screenOk(req);
}

}  // namespace Access
