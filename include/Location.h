#pragma once
#include <Arduino.h>
#include "Config.h"
#include "LocalCustoms.h"

// Where the clock is: the place of the Wi-Fi network it's on (2026-10-24).
// Each known network has its own Place (AppConfig::places, Config.h). Joining
// a network makes its place the active one - the AppConfig location fields
// the calendar downloads use, and the time-zone rule the clock's time uses.
// A network without a place gets one lookup (ip-api, via Calendar's
// background fetch); the user can accept it or pick another (search, page).
//
// All changes to the configuration happen in loop(), on the main loop task;
// the web server's task only queues them (queuePlace(), Calendar requests).
namespace Location {

    // Main loop: applies a queued choice from the page, and notices the clock
    // joining a network (WiFiManager::connectedSlot()).
    void loop(AppConfig& cfg);

    // A lookup's answer (ip-api JSON) for network `slot` - main loop only
    // (Calendar's fetch result handling). False = unusable answer.
    // asked: userSets(slot) when the lookup was asked for - a place the user set or confirmed since
    // wins (the result is dropped, said in the log; true: not a failure to retry).
    bool applyLookup(AppConfig& cfg, int slot, const String& payload, uint32_t asked, String* why = nullptr);   // why: on false, why
    // How often the user has set or confirmed network `slot`'s place this boot (a lookup asked
    // before that must not overrule it - 2026-11-20, found by web_ui wifi under load).
    uint32_t userSets(int slot);

    // A place chosen in the page for network `slot` (any task): checked,
    // completed (rule from the table), applied by loop() shortly after.
    bool queuePlace(int slot, const Place& p, String& error);

    // Network `slot` was replaced or removed: its place goes too (any task;
    // done by loop()). A new network there gets its own lookup.
    void forgetPlace(int slot);

    // The city whose customs hold where the clock is (LocalCustoms.h), or nullptr - however the place came: set,
    // approved or only looked up (the user, 2026-12-12: "a clock's location is where it is - all things"). Main loop
    // (the active place is the main loop's). Every local custom asks here, nowhere else.
    const LocalCustoms::City* localCustoms(const AppConfig& cfg);

    // The POSIX rule for an IANA zone name, from FS_TZ_TABLE; "" if not in it.
    // Reads a small file - fine on any task, not per frame.
    String posixFor(const char* tzid);

    // True for a place in Israel (Israeli calendar, the built-in time rule).
    bool isIsrael(const Place& p);

    // ── Place search (correcting a place in the page) ──
    // The clock searches, not the browser: at the parents' the laptop is on
    // the clock's own Wi-Fi, without internet. Free geocoding service
    // (open-meteo), via Calendar's background fetch.
    uint32_t requestSearch(const String& query);  // web task: the search's ask number
    String searchStatus();                        // web task: {"ask":n, "state":"idle|waiting|done|error", "results":[...]} - of search n
    bool   searchToStart(String& query);          // main loop (Calendar::update): a search is waiting
    void   searchStarted();
    bool   searchDone(int httpCode, const String& payload, String* why = nullptr);   // false = failed (why: the reason, logged by the caller)
    String searchUrl(const String& query);
}
