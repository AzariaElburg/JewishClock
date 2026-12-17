#pragma once
// ─────────────────────────────────────────────────────────────────────────────
// Every server's "wait", kept across a restart (2026-12-14, the user: a restart forgot a time server's
// "slow down", and the clock asked it again at once - "keep all of them").
//
// A server that asks the clock to wait - an HTTP 429/503 with Retry-After, ip-api's used-up minute, GitHub's
// rate limit, the mail service's own wait, a time server's kiss-o'-death - is held here by a key (the module
// that obeys it names it: "host:www.hebcal.com", "feed", "mail", "ntp-rate:NAME", "ntp-refused:NAME").
// Kept in SERVER_WAITS_PATH, written on a still screen like every write the clock does by itself.
//
// After a restart the clock has no time yet, so it can't tell how much of a wait went by while it was off:
// the rest counts from the start (never shorter than asked - a wait errs on the polite side), and once the
// clock has its time a wait made with a known end ends then (a week's "go away" doesn't start again at every
// restart). A wait made before the first sync gets its end at the sync.
// ─────────────────────────────────────────────────────────────────────────────
#include <Arduino.h>
#include <stdint.h>

namespace ServerWaits {

// The longest wait taken from the file (a value beyond it there - a file not written by this code - is taken as
// this). Above every wait the clock keeps: NTPManager.cpp static_asserts its longest (KOD_DENY_WAIT_MS) against it.
constexpr int64_t KEPT_MAX_MS = 30LL * 24 * 3600 * 1000;

void    begin();                                  // the file read - after the flash mounted, before the services start
void    hold(const String& key, int64_t untilMs);  // that server asked us to wait until this uptime (a shorter one
                                                   // never shortens a wait already there)
int64_t untilMs(const String& key);                // the uptime its wait ends; 0 = none, or over
void    clear(const String& key);                  // it answered well: its wait is over
void    service(bool now = false);                 // the main loop: written on a still screen; now = before a restart
bool    writeIsWaiting();                          // a change is waiting to be written

}  // namespace ServerWaits
