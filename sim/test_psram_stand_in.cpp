// =============================================================================
// test_psram_stand_in.cpp - the full simulator's PSRAM stand-in (sim_heap.cpp) against what
// ESP-IDF's heap_caps_* promise (esp_heap_caps.h), and the one user that depends on it most:
// ArduinoJson through the clock's own PsramJsonAllocator, parsing a calendar-sized answer with
// PSRAM almost full - every amount of free memory from none to more than the parse needs.
// Built and run by sim/test_psram_stand_in.py.
//
// Why (2026-11-30): with PSRAM almost full the stand-in's realloc failed a SHRINK, which the
// real heap never does (it trims the block in place); ArduinoJson relies on that ("realloc to
// smaller can't fail") and the simulated clock crashed in ~JsonDocument after a "NoMemory" parse
// of the Hebcal answer - once in ~80 full runs (resilience low_memory), 2 in 15 drills alone.
// Here every free amount is tried, so it is found every time, in a second.
// =============================================================================
#include <Arduino.h>
#include <esp_heap_caps.h>
#include <ArduinoJson.h>
#include "PsramJsonAllocator.h"
#include <cstdio>
#include <string>

void sim_psram_hog(double freePct);   // sim_heap.cpp
size_t sim_psram_used();
void simInstallCrashReport(const char* threadName);   // sim_win.cpp: a crash says where
EspClass ESP;
uint32_t EspClass::getFreeHeap() { return 250000; }      // internal RAM: not what this checks
uint32_t EspClass::getMaxAllocHeap() { return 150000; }
uint32_t EspClass::getMinFreeHeap() { return 200000; }

static int g_failed = 0;
static void check(const char* what, bool ok) {
    if (!ok) { printf("WRONG: %s\n", what); g_failed++; }
}

// A Hebcal-like answer: items with dates, categories and Hebrew titles (strings the parser copies).
static std::string calendarJson(int items) {
    std::string s = "{\"title\":\"Hebcal\",\"items\":[";
    for (int i = 0; i < items; i++) {
        char item[400];
        snprintf(item, sizeof(item), "%s{\"title\":\"\xD7\x94\xD7\x93\xD7\x9C\xD7\xA7\xD7\xAA \xD7\xA0\xD7\xA8\xD7\x95\xD7\xAA %d\","
                 "\"date\":\"2026-12-%02dT16:%02d:00+02:00\",\"category\":\"%s\",\"title_orig\":\"Candle lighting %d\","
                 "\"hebrew\":\"\xD7\x94\xD7\x93\xD7\x9C\xD7\xA7\xD7\xAA %d\",\"memo\":\"item %d of the answer\"}",
                 i ? "," : "", i, 1 + i % 28, i % 60, i % 3 ? "candles" : "hebdate", i, i, i);
        s += item;
    }
    return s + "]}";
}

int main() {
    setvbuf(stdout, nullptr, _IONBF, 0);   // every line out before a crash
    simInstallCrashReport("main");
    // ESP-IDF's promises (esp_heap_caps.h; heap_caps_base.c).
    {
        void* p = heap_caps_malloc(1000, MALLOC_CAP_SPIRAM);
        check("malloc(1000) gives a block", p != nullptr);
        sim_psram_hog(0);   // every byte taken
        check("PSRAM full: malloc(16) gives NULL", heap_caps_malloc(16, MALLOC_CAP_SPIRAM) == nullptr);
        void* q = heap_caps_realloc(p, 400, MALLOC_CAP_SPIRAM);
        check("PSRAM full: realloc to a smaller size still succeeds (in place)", q == p);
        if (q) p = q;
        void* r = heap_caps_realloc(p, 5000, MALLOC_CAP_SPIRAM);
        check("PSRAM full: realloc to a larger size gives NULL", r == nullptr);
        if (r) p = r;
        sim_psram_hog(-1);
        size_t before = sim_psram_used();
        check("realloc(p, 0) frees p and gives NULL", heap_caps_realloc(p, 0, MALLOC_CAP_SPIRAM) == nullptr && sim_psram_used() < before);
        void* z = heap_caps_malloc(0, MALLOC_CAP_SPIRAM);
        check("malloc(0) gives NULL", z == nullptr);
        heap_caps_free(z);
        check("calloc with an overflowing count x size gives NULL", heap_caps_calloc((size_t)1 << 40, (size_t)1 << 40, MALLOC_CAP_SPIRAM) == nullptr);
        check("all given back", sim_psram_used() == 0);
    }

    // The calendar's parse (Calendar.cpp parseManifestInto) at every amount of free PSRAM.
    const std::string json = calendarJson(120);
    const size_t base = sim_psram_used();   // 0 - unless a check above found the stand-in wrong
    size_t need = 0;
    {
        JsonDocument doc(PsramJsonAllocator::instance());
        DeserializationError err = deserializeJson(doc, json);
        check("with PSRAM free the answer parses", !err);
        need = sim_psram_used() - base + 4096;
    }
    const double total = (double)heap_caps_get_total_size(MALLOC_CAP_SPIRAM);
    int noMemory = 0, parsed = 0, tries = 0;
    for (size_t freeBytes = 0; freeBytes <= need; freeBytes += 8, tries++) {
        sim_psram_hog(freeBytes * 100.0 / total);
        {
            JsonDocument* doc = new JsonDocument(PsramJsonAllocator::instance());
            DeserializationError err = deserializeJson(*doc, json);   // a crash here or below: the stand-in broke a promise
            if (err == DeserializationError::NoMemory) noMemory++;
            else if (!err && (*doc)["items"].size() == 120) parsed++;
            delete doc;
        }
        sim_psram_hog(-1);
        if (sim_psram_used() != base) { check("after each parse all PSRAM given back", false); break; }
    }
    printf("parse at %d free amounts (0..%u bytes, every 8): %d NoMemory, %d parsed whole\n", tries, (unsigned)need, noMemory, parsed);
    check("some amounts too small (NoMemory)", noMemory > 0);
    check("the largest amounts enough", parsed > 0);
    check("every try either NoMemory or the whole answer", noMemory + parsed == tries);

    if (g_failed) { printf("%d WRONG\n", g_failed); return 1; }
    printf("ALL CORRECT\n");
    return 0;
}
