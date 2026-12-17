#pragma once
// ─────────────────────────────────────────────────────────────────────────────
// Access: who may use the clock's web pages (the user, 2026-11-28). Two settings, both off by default:
//
//  - Page password (config "pageLock": "off" | "ap" = the same as the clock's own Wi-Fi password |
//    "own" = one of its own, kept only as a salted hash). On: EVERY page and request, through either
//    network, needs a login first - except the login page itself and its few requests (Need::Open).
//    A login gives this browser a cookie (HttpOnly, SameSite=Strict) valid until the password changes or
//    is turned off. Wrong passwords: LOGIN_FREE_TRIES, then a wait that doubles (all browsers together).
//  - Screen code (config "screenCode"): the actions that hand out or replace everything (backup, Excel
//    export, restore, factory reset, installing an update, an update key, events import, these two
//    settings) also need a code the clock shows on its own screen - only someone who can see the clock
//    can do them. Right: this browser may do them for SCREEN_OK_MS (until a restart at most).
//  - Forgot the password: the login page asks for a screen code; typing it turns the password off.
//
// Every route is registered through WebUI's route() with its Need (scripts/check_rules.py: no
// server->on() anywhere else), checked before the handler - and before every piece of an upload, so a
// refused upload writes nothing. A refusal: 401 + header X-Access: login | screen-code (the pages act on
// that, never on words); a page (not /api/) asked for without a login: 302 to /login.
// Plain HTTP: anyone who can read the home Wi-Fi's traffic (its password) could read a password typed
// here - the clock has no certificate. The screen code is safe from that (it is on the screen).
// ─────────────────────────────────────────────────────────────────────────────
#include <Arduino.h>
#include <ArduinoJson.h>

class AsyncWebServerRequest;
class AsyncWebServerResponse;
struct AppConfig;

namespace Access {

enum class Need { Open, Page, Screen };

void begin(AppConfig* cfg);                              // after the settings loaded (its key from the chip's NVS)

bool allowed(AsyncWebServerRequest* req, Need need);     // may this request go ahead?
void refuse(AsyncWebServerRequest* req, Need need);      // the answer when not

bool passwordOn();                                       // a login needed now
bool screenCodeOn();

// Login (web task). "" = right; else why not, in the clock's words. waitS > 0: no try before then;
// untried: refused without looking at the password (a wait was on).
String login(const String& password, int& waitS, bool& untried);
void addLoginCookie(AsyncWebServerResponse* res);        // after login() said "" (or the password set here)
void addLogoutCookie(AsyncWebServerResponse* res);

// The screen code, shown on the clock for SCREEN_CODE_SHOW_MS: purpose "recover" (typed in: the
// password off) or "screen" (typed in: the actions above, for a while). "" = shown; else why not.
String showCode(const String& purpose, int& waitS);
// The code typed in: "" = right (purpose done; for "screen" its cookie goes on res); else why not.
String checkCode(const String& code, AsyncWebServerResponse* res);
String codeOnScreen();                                   // the main loop: the still text to show, "" = none

// The settings (web task; routed Need::Screen). mode "off" | "ap" | "own" (with its password). "" = saved.
String setPassword(const String& mode, const String& password);
String setScreenCode(bool on);
void stateJson(JsonObject o, AsyncWebServerRequest* req);   // /api/access: the settings, logged in or not

}  // namespace Access
