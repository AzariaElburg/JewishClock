#include "WiFiLock.h"

#include "TimedLock.h"

namespace {
TimedLock s_lock("WiFi");   // a long wait or hold is logged, naming both sides (TimedLock.h)
}

void WiFiLock::begin() { s_lock.begin(); }
void WiFiLock::take(const char* site, int line) { s_lock.take(site, line); }
void WiFiLock::give() { s_lock.give(); }
bool WiFiLock::heldByCurrentTask() { return s_lock.heldByCurrentTask(); }
