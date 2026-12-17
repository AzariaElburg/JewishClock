#include "NTPLock.h"

#include "TimedLock.h"

namespace {
TimedLock s_lock("NTP");   // a long wait or hold is logged, naming both sides (TimedLock.h)
}

void NTPLock::begin() { s_lock.begin(); }
void NTPLock::take(const char* site, int line) { s_lock.take(site, line); }
void NTPLock::give() { s_lock.give(); }
