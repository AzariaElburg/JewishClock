#include "DisplayLock.h"

#include "TimedLock.h"

namespace {
TimedLock s_lock("Display");   // a long wait or hold is logged, naming both sides (TimedLock.h)
}

void DisplayLock::begin() { s_lock.begin(); }
void DisplayLock::take(const char* site, int line) { s_lock.take(site, line); }
void DisplayLock::give() { s_lock.give(); }
