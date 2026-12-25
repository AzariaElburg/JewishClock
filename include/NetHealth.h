#pragma once
// ─────────────────────────────────────────────────────────────────────────────
// Is the internet there? (2026-11-21, the user: "no reply does not necessarily mean we are refused -
// it could be a real internet outage. Verify somewhere else whether it is the time server or the
// internet; if it is the internet, don't rest the time servers - keep watching the connection, and
// the moment we are online again, get the time.")
//
// Evidence, from any part of the clock: an answer from any server - an HTTP status (Hebcal, the
// place lookup, the update feed), a time server's reply - is heard(). When a time server is silent,
// NTPManager asks for a check at once (checkNow()): the download task makes one small request
// elsewhere (CONNECTIVITY_CHECK_URL, Config.h) and NTPManager decides on what it finds - anything
// heard since = the internet is there; the check failed = it isn't. While it isn't, probeWanted()
// repeats the check at most every PROBE_MIN_GAP_MS (the user, 2026-11-21: "cheap monitoring").
//
// The check itself (2026-12-14, the user: "check and verify where the problem is" - "why not ping 8.8.8.8 and a
// few well-known fixed addresses?"): a ping to INTERNET_PING_ADDRESSES (Config.h), by address - it needs no name
// service, so "the internet is down" and "only names are down" are told apart. A network that answers no ping
// while the web check (CONNECTIVITY_CHECK_URL, by name) works: ping is blocked there - the web check from then on,
// ping tried again daily and on the next network. With the internet there, the names are checked too: the
// clock's name servers asked for NAME_CHECK_NAMES - the network's own, then the backups (Config.h
// BACKUP_NAME_SERVERS, 2026-12-18; lwIP moves on by itself) - an answer from lwIP's memory is not an answer (the
// next name; all from memory: not decided). Names failing with the internet there = no name service answers,
// nobody else to blame (NTPManager, the calendar's cause line).
// ─────────────────────────────────────────────────────────────────────────────
#include <stdint.h>
#include <Arduino.h>

namespace NetHealth {

// Who asks for an internet check (2026-12-19, the user: "mark the requests so we know which one"): carried to the
// log line the check writes when it runs (logInternetCheckStartedAfter) - log only, it changes nothing about when or
// how the clock checks. Several asking before the check runs: the first is named, "and N more" says the rest.
enum class Asker : uint8_t {
    TIME_SERVER,         // a time server was silent
    TIME_SERVER_NAME,    // a time server's name had no address
    CALENDAR_DOWNLOAD,   // the calendar's download (Hebcal) got no answer
    PLACE_LOOKUP,        // a place lookup or city search got no answer
    UPDATE_FEED,         // the update feed got no answer
    UPDATE_DOWNLOAD,     // the update package's download got no answer
    MAIL_SERVICE,        // the update emails' service got no answer
    EARLIER_CHECK,       // the earlier check found no internet (or no names): watched until it answers
    COUNT
};

void    heard();                       // a server answered us (any task)
// Every request's end, with its HTTPClient code (2026-12-06, the router outage: downloads failed for 8
// minutes and nothing asked whether the internet was there - only a silent time server did, every 6 h):
// an answer (> 0) = heard(); none at all = the internet checked (at most every PROBE_MIN_GAP_MS), `asker` = that request.
void    requestEnded(int httpCode, Asker asker);
bool    heardSince(int64_t uptimeMs);  // something answered at or after that moment
bool    checkedDownSince(int64_t uptimeMs);   // a check finished after that moment and found no internet
void    checkNow(Asker asker);         // a check as soon as the download task can (a time server silent)
void    probeWanted(Asker asker);      // the internet gone: check again - at most every PROBE_MIN_GAP_MS
void    probeInTask();                 // the download task (Calendar.cpp): the check, if wanted
bool    down();                        // the last check found no internet (until something answers)
int64_t downForMs();                   // since when the checks find no internet (0: it is there)
// The main loop, on a network: while down() or namesDown(), checked again until it is put right. No check while
// nothing needs the internet (the user, 2026-12-06) - only a failed request starts one.
void    loop(bool onNetwork);

// The names, decided by a check (above). NOT_DECIDED: no check about names since that moment yet; UNKNOWN: one
// ran but could not tell (every check name answered from memory, or none could be asked).
enum class Names : uint8_t { NOT_DECIDED, WORK, DOWN, UNKNOWN };
Names   namesSince(int64_t uptimeMs);  // the names' verdict of a check finished at or after that moment
bool    namesDown();                   // the last decided check: the internet there, the name service not answering
void    namesWorked();                 // a real lookup just got an address (not from lwIP's memory): names work
bool    pingBlocked();                 // this network answers no ping (the web check is used instead)

// A server asked us to wait this many seconds (Retry-After, a reset moment, a service's retryAfter):
// the uptime (Uptime::ms()) to wait until - a margin longer (the user, 2026-11-28: never "on the first
// moment" - clocks, time zones, leap seconds and NTP corrections slip). Every server's wait, through this.
int64_t waitUntilMs(int64_t seconds);

// A request's failure for a log line (2026-12-02, the user: what, why, with which parameters) - every
// download's, through this: "HTTP 503 from hebcal.com after 812 ms" / "connection refused (TLS: ...)
// to hebcal.com after 5012 ms". `tlsWhy`: the secure client's lastError() text, "" or null if none.
String describeFailure(int httpCode, const String& host, int64_t tookMs, const char* tlsWhy = nullptr);

// An answer that came but can't be used, for a log line: "<what> (N bytes, begins "...")" - its first
// bytes tell an error page or a rate-limit note from a cut-off answer.
String describeAnswer(const char* what, const String& payload);

// lwIP's err_t by name, for a log line ("ERR_RTE no route", "err -20"): lwIP's own lwip_strerr()
// exists only in its debug builds.
const char* lwipErrName(int err);

// A URL's host ("https://script.google.com/macros/..." -> "script.google.com"), for those lines.
String hostOf(const String& url);

}  // namespace NetHealth
