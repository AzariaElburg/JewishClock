#include "ClockNvs.h"
#include "Config.h"
#include "DiagnosticLog.h"
#include "Texts.h"

#include <Preferences.h>

namespace ClockNvs {

String getString(const char* key) {
    Preferences nvs;
    if (!nvs.begin(CLOCK_NVS_NAMESPACE, true)) return "";   // read-only: fails while nothing was ever written there
    String s = nvs.isKey(key) ? nvs.getString(key, "") : String();
    nvs.end();
    return s;
}

bool putString(const char* key, const String& value) {
    Preferences nvs;
    bool ok = nvs.begin(CLOCK_NVS_NAMESPACE, false) && nvs.putString(key, value) == value.length();
    nvs.end();
    if (!ok) DiagnosticLog::record("NVS", Texts::logNvsKeyNotWritten, key, CLOCK_NVS_NAMESPACE);
    return ok;
}

bool remove(const char* key) {
    Preferences nvs;
    if (!nvs.begin(CLOCK_NVS_NAMESPACE, false)) {
        DiagnosticLog::record("NVS", Texts::logNvsKeyNotRemoved, key, CLOCK_NVS_NAMESPACE);
        return false;
    }
    bool ok = !nvs.isKey(key) || nvs.remove(key);
    nvs.end();
    if (!ok) DiagnosticLog::record("NVS", Texts::logNvsKeyNotRemoved, key, CLOCK_NVS_NAMESPACE);
    return ok;
}

}
