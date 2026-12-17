#include "SettingsLock.h"

#include <mutex>

// The settings' one lock (SettingsLock.h). Its own file, as every lock's (EventsLock.cpp, DisplayLock.cpp...):
// a program built from a few of the clock's files (sim/test_brightness.py) takes this one, not all of Storage.
namespace {
std::recursive_mutex& settingsMutex() {
    static std::recursive_mutex m;
    return m;
}
thread_local int t_settingsHeld = 0;   // this task's Guards (the order rule's check, Storage::saveConfig())
}

SettingsLock::Guard::Guard() { settingsMutex().lock(); t_settingsHeld++; }
SettingsLock::Guard::~Guard() { t_settingsHeld--; settingsMutex().unlock(); }

bool SettingsLock::heldHere() { return t_settingsHeld > 0; }

std::unique_ptr<AppConfig> SettingsLock::copy(const AppConfig& cfg) {
    std::unique_ptr<AppConfig> c(new AppConfig);
    Guard g;
    *c = cfg;
    return c;
}
