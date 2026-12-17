#include "NTPManager.h"
#include <time.h>

// NTPManager::localNowText() (NTPManager.h) - its own file: it needs only getLocalEpoch(), so the screen
// simulator (sim/build.py, its own NTPManager) builds the same code instead of a copy.
namespace NTPManager {

String localNowText() {
    time_t t = getLocalEpoch();
    if (t <= 0) return "";
    struct tm tm;
    gmtime_r(&t, &tm);   // getLocalEpoch(): local time counted as if UTC
    char b[64];   // room for any int the compiler can imagine (no truncation warning); real dates take 16
    snprintf(b, sizeof(b), "%04d-%02d-%02d %02d:%02d", tm.tm_year + 1900, tm.tm_mon + 1, tm.tm_mday, tm.tm_hour, tm.tm_min);
    return b;
}

}
