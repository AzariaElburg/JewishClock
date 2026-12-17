// The clock's own calculations against Hebcal's real answers (sim/hebcal_reference.json,
// made by sim/make_hebcal_reference.py): the Hebrew date of every day of 21 Hebrew years
// (JewishDateEngine - dates every event, and today when there is no download), sunset and
// צאת הכוכבים for 8 extreme places (SunTimes - used when Hebcal has no time for today),
// the reading of Hebcal's own date text (parseHebcalDate - what the clock now uses), and 25 years of
// yahrzeits / Hebrew birthdays for the hard cases (30 Cheshvan, 30 Kislev, Adar I/II); and every
// date from Hebcal's own library offline (sim/hebcal_dates.mjs, 2026-12-12 - see everyDate()).
// Built and run by sim/test_own_calculations_vs_hebcal.py.
#include <Arduino.h>
#include <ArduinoJson.h>
#include <math.h>
#include <stdio.h>
#include <string.h>
#include <string>
#include "DateRules.h"
#include "JewishDateEngine.h"
#include "SunTimes.h"

static int g_checks = 0, g_failed = 0;
static void check(bool ok, const char* what) {
    g_checks++;
    if (!ok) { g_failed++; if (g_failed <= 40) printf("FAILED: %s\n", what); }
}

static long absOf(const char* iso) {
    int y, m, d;
    sscanf(iso, "%d-%d-%d", &y, &m, &d);
    return JewishDateEngine::gregorianToAbsolute(y, m, d);
}
static GregorianDate gregOf(long abs) {
    // Gregorian date of an absolute day: from a year's start, walked forward (a few hundred steps at most).
    int y = (int)(abs / 365.2425) + 1;
    while (JewishDateEngine::gregorianToAbsolute(y + 1, 1, 1) <= abs) y++;
    while (JewishDateEngine::gregorianToAbsolute(y, 1, 1) > abs) y--;
    int m = 1;
    while (m < 12 && JewishDateEngine::gregorianToAbsolute(y, m + 1, 1) <= abs) m++;
    return GregorianDate{y, m, (int)(abs - JewishDateEngine::gregorianToAbsolute(y, m, 1)) + 1, false};
}

static void hebrewDates(JsonObject years) {
    long days = 0;
    for (JsonPair yp : years) {
        int hy = atoi(yp.key().c_str());
        JsonArray starts = yp.value().as<JsonArray>();
        for (size_t i = 0; i < starts.size(); i++) {
            int month = starts[i][0];
            long first = absOf(starts[i][1]);
            // The month runs to the next month's first day; Elul (the year's last) is always 29 days.
            long end = (i + 1 < starts.size()) ? absOf(starts[i + 1][1]) : first + 29;
            char what[160];
            snprintf(what, sizeof(what), "1 of month %d of %d = %s (Hebcal) back from Hebrew", month, hy, (const char*)starts[i][1]);
            GregorianDate back = JewishDateEngine::calculateGregorian(HebrewDate{hy, month, 1});
            check(JewishDateEngine::gregorianToAbsolute(back.year, back.month, back.day) == first, what);
            for (long a = first; a < end; a++, days++) {
                HebrewDate h = JewishDateEngine::calculateHebrew(gregOf(a));
                int want = (int)(a - first) + 1;
                snprintf(what, sizeof(what), "%d/%d/%d (Hebcal) - own %d/%d/%d", want, month, hy, h.day, h.month, h.year);
                check(h.year == hy && h.month == month && h.day == want, what);
            }
        }
        check(starts.size() == (JewishDateEngine::isHebrewLeapYear(hy) ? 13u : 12u), "months in a year (leap year rule)");
    }
    printf("Hebrew dates: %ld days of %u years\n", days, (unsigned)years.size());
}

static void hebcalText(JsonObject years) {
    struct { const char* s; bool ok; int y, m, d; } cases[] = {
        {"20 Tevet 5787", true, 5787, 4, 20},     {"1 Sh'vat 5786", true, 5786, 5, 1},
        {"1 Adar I 5787", true, 5787, 6, 1},      {"30 Adar I 5787", true, 5787, 6, 30},
        {"1 Adar II 5787", true, 5787, 13, 1},    {"29 Adar 5786", true, 5786, 6, 29},
        {"1 Adar 5787", false, 0, 0, 0},          // plain Adar in a leap year
        {"1 Adar I 5786", false, 0, 0, 0},        // Adar I in a common year
        {"1 Adar II 5786", false, 0, 0, 0},       {"30 Adar 5786", false, 0, 0, 0},
        {"1 Tishrei 6000", true, 6000, 1, 1},     {"29 Elul 5999", true, 5999, 12, 29},
        {"30 Elul 5786", false, 0, 0, 0},         {"0 Tevet 5787", false, 0, 0, 0},
        {"31 Tevet 5787", false, 0, 0, 0},        {"20 Teveth 5787", false, 0, 0, 0},
        {"Tevet 5787", false, 0, 0, 0},           {"20 Tevet", false, 0, 0, 0},
        {"20 Tevet 5787x", false, 0, 0, 0},       {"", false, 0, 0, 0},
    };
    for (auto& c : cases) {
        HebrewDate h{0, 0, 0};
        bool ok = JewishDateEngine::parseHebcalDate(c.s, h);
        char what[96];
        snprintf(what, sizeof(what), "Hebcal text \"%s\" -> %s", c.s, c.ok ? "read" : "refused");
        check(ok == c.ok && (!ok || (h.year == c.y && h.month == c.m && h.day == c.d)), what);
    }
    // 30 Cheshvan / 30 Kislev: read only in a year that has it - the lengths from Hebcal's own month starts.
    int checked = 0;
    for (JsonPair yp : years) {
        int hy = atoi(yp.key().c_str());
        JsonArray s = yp.value().as<JsonArray>();
        for (int k = 1; k <= 2 && k + 1 < (int)s.size(); k++) {   // [1] Cheshvan, [2] Kislev
            bool has30 = absOf(s[k + 1][1]) - absOf(s[k][1]) == 30;
            char text[40], what[96];
            snprintf(text, sizeof(text), "30 %s %d", k == 1 ? "Cheshvan" : "Kislev", hy);
            HebrewDate h;
            snprintf(what, sizeof(what), "Hebcal text \"%s\" -> %s", text, has30 ? "read" : "refused");
            check(JewishDateEngine::parseHebcalDate(text, h) == has30, what);
            checked++;
        }
    }
    printf("Hebcal date texts: %u fixed + %d 30th-day cases\n", (unsigned)(sizeof(cases) / sizeof(cases[0])), checked);
}

static void zmanim(JsonArray places) {
    int n = 0, none = 0;
    double worst = 0;
    for (JsonObject p : places) {
        double lat = p["lat"], lon = p["lon"];
        for (JsonArray row : p["days"].as<JsonArray>()) {
            int y, m, d;
            sscanf(row[0].as<const char*>(), "%d-%d-%d", &y, &m, &d);
            for (int k = 0; k < 2; k++) {
                double mine = 0;
                bool ok = SunTimes::eveningUtcMin(y, m, d, lat, lon, k ? SunTimes::TZEIT_DEG : SunTimes::SUNSET_DEG, mine);
                char what[160];
                if (row[1 + k].isNull()) {
                    none++;
                    snprintf(what, sizeof(what), "%s %s %s: Hebcal has none, own %s", (const char*)p["place"], (const char*)row[0],
                             k ? "tzeit" : "sunset", ok ? "has one" : "none");
                    check(!ok, what);
                } else {
                    double ref = row[1 + k].as<double>();
                    double diff = ok ? fabs(mine - ref) : 999;
                    if (ok && diff > worst) worst = diff;
                    snprintf(what, sizeof(what), "%s %s %s: Hebcal %.0f min UTC, own %.1f", (const char*)p["place"], (const char*)row[0],
                             k ? "tzeit" : "sunset", ref, ok ? mine : -1.0);
                    check(diff <= 1.0, what);   // Hebcal's times are whole minutes
                }
                n++;
            }
        }
    }
    printf("Sunset/tzeit: %d times of %u places (%d where the sun doesn't get that low), worst %.2f min\n",
           n, (unsigned)places.size(), none, worst);
}

// Yahrzeits and Hebrew birthdays (resolveYahrzeit / resolveBirthdayOrAnniversary - ported from
// Hebcal) against Hebcal's own yahrzeit API, 25 years of each hard case (2026-11-18).
static void anniversaries(JsonArray cases) {
    int n = 0;
    for (JsonObject c : cases) {
        int gy, gm, gd;
        sscanf(c["g"].as<const char*>(), "%d-%d-%d", &gy, &gm, &gd);
        HebrewDate orig = JewishDateEngine::calculateHebrew(GregorianDate{gy, gm, gd, false});
        bool yahrzeit = strcmp(c["type"] | "", "Yahrzeit") == 0;
        for (JsonArray d : c["dates"].as<JsonArray>()) {
            HebrewDate want{0, 0, 0};
            JewishDateEngine::parseHebcalDate(d[1].as<const char*>(), want);
            HebrewDate mine = yahrzeit ? JewishDateEngine::resolveYahrzeit(want.year, orig)
                                       : JewishDateEngine::resolveBirthdayOrAnniversary(want.year, orig);
            GregorianDate g = JewishDateEngine::calculateGregorian(mine);
            char gs[16], what[200];
            snprintf(gs, sizeof(gs), "%04d-%02d-%02d", g.year, g.month, g.day);
            snprintf(what, sizeof(what), "%s of %s (%s) in %d: Hebcal %s = %s, own %d/%d/%d = %s",
                     c["type"].as<const char*>(), c["case"].as<const char*>(), c["g"].as<const char*>(), want.year,
                     d[1].as<const char*>(), d[0].as<const char*>(), mine.day, mine.month, mine.year, gs);
            check(want.year > 0 && mine.year == want.year && mine.month == want.month && mine.day == want.day && strcmp(gs, d[0]) == 0, what);
            n++;
            // The same date without its year (an event saved with no year), where the date itself says what its
            // year was - it must land where Hebcal puts it with its year:
            //  - Adar II (Adar B): only a leap year has it (2026-12-11: a birthday went a month late, to Nisan);
            //  - 30 Adar: only a leap year's Adar A has a 30th (2026-12-12, the user: "like Hebcal");
            //  - plain Adar of a common year: what "Adar" without a year means (birthday -> Adar B in leap years,
            //    yahrzeit -> Adar A);
            //  - a birthday on 30 Cheshvan / 30 Kislev: its rule needs only the target year.
            // (A yahrzeit on 30 Cheshvan / Kislev depends on its first anniversary - no year, nothing to compare.)
            bool yearSaysItself = orig.month == HebrewMonths::ADAR_II
                || (orig.month == HebrewMonths::ADAR && (orig.day == 30 || !JewishDateEngine::isHebrewLeapYear(orig.year)))
                || (!yahrzeit && orig.day == 30 && (orig.month == HebrewMonths::CHESHVAN || orig.month == HebrewMonths::KISLEV));
            if (yearSaysItself) {
                HebrewDate noYear = yahrzeit ? JewishDateEngine::resolveYahrzeit(want.year, HebrewDate{0, orig.month, orig.day})
                                             : JewishDateEngine::resolveBirthdayOrAnniversary(want.year, HebrewDate{0, orig.month, orig.day});
                snprintf(what, sizeof(what), "%s of %s without its year, in %d: Hebcal %s, own %d/%d/%d",
                         c["type"].as<const char*>(), c["case"].as<const char*>(), want.year, d[1].as<const char*>(),
                         noYear.day, noYear.month, noYear.year);
                check(noYear.year == want.year && noYear.month == want.month && noYear.day == want.day, what);
                n++;
            }
        }
    }
    printf("Yahrzeits / Hebrew birthdays: %d dates of %u cases\n", n, (unsigned)cases.size());
}

// One anniversary case of the every-date file: its results in years first.. ("month.day" each, "-" = none),
// against the clock's own rule for the original date (year 0 = saved without its year).
static int compareYears(const char* type, HebrewDate orig, const char* results, int first, const char* label) {
    bool yahrzeit = type[0] == 'y';
    int n = 0;
    const char* p = results;
    for (int t = first; *p; t++) {
        const char* comma = strchr(p, ',');
        std::string one(p, comma ? (size_t)(comma - p) : strlen(p));
        p = comma ? comma + 1 : p + strlen(p);
        if (one == "-") continue;
        int wm = 0, wd = 0;
        sscanf(one.c_str(), "%d.%d", &wm, &wd);
        HebrewDate mine = yahrzeit ? JewishDateEngine::resolveYahrzeit(t, orig) : JewishDateEngine::resolveBirthdayOrAnniversary(t, orig);
        char what[200];
        snprintf(what, sizeof(what), "%s %s %d/%d/%d in %d: Hebcal %d/%d, own %d/%d/%d", label, yahrzeit ? "yahrzeit" : "birthday",
                 orig.day, orig.month, orig.year, t, wd, wm, mine.day, mine.month, mine.year);
        check(mine.year == t && mine.month == wm && mine.day == wd, what);
        n++;
    }
    return n;
}

// Every date (sim/hebcal_dates.mjs, Hebcal's own library offline - 2026-12-12): 600 years of Hebrew dates, every
// day of 20 years as a birthday and a yahrzeit in 30 later years, every month/day saved without its year.
static void everyDate(JsonDocument& doc) {
    printf("Every date, from %s:\n  ", (const char*)(doc["library"] | "?"));
    hebrewDates(doc["hebrewYears"].as<JsonObject>());
    int n = 0, cases = 0;
    int first = doc["targets"][0];
    for (JsonObject c : doc["anniversaries"].as<JsonArray>()) {
        n += compareYears(c["type"], HebrewDate{c["oy"], c["m"], c["d"]}, c["r"], first, "with its year:");
        cases++;
    }
    printf("  with their year: %d dates of %d birthdays/yahrzeits\n", n, cases);
    n = cases = 0;
    first = doc["noYearTargets"][0];
    for (JsonObject c : doc["noYear"].as<JsonArray>()) {
        n += compareYears(c["type"], HebrewDate{0, c["m"], c["d"], c["adarA"] | false}, c["r"], first,
                          (c["adarA"] | false) ? "Adar A by name, without its year:" : "without its year:");
        cases++;
    }
    printf("  without a year: %d dates of %d month/day cases\n", n, cases);
    // Gregorian: every month/day in every year 1900-2400 - the day itself, or 28 Feb for 29 Feb in a common year
    // (the user, 2026-12-12: "like most of the world").
    n = 0;
    for (int y = 1900; y <= 2400; y++)
        for (int m = 1; m <= 12; m++)
            for (int d = 1; d <= 31; d++) {
                long got = DateRules::resolveGregorian(y, m, d);
                bool exists = DateRules::validGregorian(0, m, d);
                int wantD = (m == 2 && d == 29 && !DateRules::gregorianLeap(y)) ? 28 : d;
                long want = exists ? JewishDateEngine::gregorianToAbsolute(y, m, wantD) : DateRules::RESOLVE_NONE;
                char what[96];
                snprintf(what, sizeof(what), "Gregorian %d/%d in %d", d, m, y);
                check(got == want, what);
                n++;
            }
    printf("  Gregorian: %d month/day/year cases\n", n);
}

static bool readJson(const char* path, JsonDocument& doc) {
    FILE* f = fopen(path, "rb");
    if (!f) { printf("no %s\n", path); return false; }
    std::string text;
    char buf[4096];
    size_t got;
    while ((got = fread(buf, 1, sizeof(buf), f)) > 0) text.append(buf, got);
    fclose(f);
    if (deserializeJson(doc, text.c_str(), text.size())) { printf("%s not readable\n", path); return false; }
    return true;
}

int main(int argc, char** argv) {
    if (argc < 3) { printf("usage: test_own_calculations_vs_hebcal REFERENCE.json EVERY_DATE.json\n"); return 2; }
    JsonDocument doc;
    if (!readJson(argv[1], doc)) return 2;
    hebrewDates(doc["hebrewYears"].as<JsonObject>());
    hebcalText(doc["hebrewYears"].as<JsonObject>());
    zmanim(doc["zmanim"].as<JsonArray>());
    anniversaries(doc["anniversaries"].as<JsonArray>());
    JsonDocument every;
    if (!readJson(argv[2], every)) return 2;
    everyDate(every);
    printf("== %d checks, %d failed ==\n", g_checks, g_failed);
    if (!g_failed) printf("own calculations vs Hebcal test: ALL CORRECT\n");
    return g_failed ? 1 : 0;
}
