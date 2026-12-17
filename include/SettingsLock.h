#pragma once
#include <memory>
#include "Config.h"   // AppConfig

// The settings in memory (AppConfig - main.cpp's g_cfg) have one lock (2026-12-06). The web task changes them
// on core 0 while the main loop reads and saves them on core 1; until then nothing guarded them, and a save
// measured the file, then wrote it, both from the live settings (ArduinoJson keeps a text by its pointer):
// a change between the two wrote 2643 bytes where 2631 were measured (caught: the old file kept) - and one of
// the same length would have written a setting half old, half new, unseen.
//
// The rules:
//  - Every CHANGE of the settings holds a Guard - just for the change itself: assignments, copies, the pure
//    Storage helpers (clampConfig, readContent...). Never a flash write, never another module's lock (a call
//    that takes one comes after the Guard's scope): then no order of locks can freeze the two tasks.
//  - A SAVE, and a web answer that sends the settings, works from copy(): taken under the lock, used without it.
//  - The main loop's own READS of single values need nothing (it is the one task that also changes them only
//    under the lock, and a web change of a number is one store).
// Recursive: a helper that locks may be called from code that already holds it.
namespace SettingsLock {
    struct Guard {
        Guard();
        ~Guard();
        Guard(const Guard&) = delete;
        Guard& operator=(const Guard&) = delete;
    };
    // The settings as one consistent whole, for a save or an answer (on the heap: AppConfig is a few KB and
    // the web task's stack is small).
    std::unique_ptr<AppConfig> copy(const AppConfig& cfg);
    // This task holds a Guard (Storage::saveConfig() checks the order rule with it).
    bool heldHere();
}
