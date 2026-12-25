// =============================================================================
// Storage.cpp
// JewishClock - LittleFS persistent storage implementation.
// =============================================================================

#include "Storage.h"
#include "WritesUnderWay.h"
#include "Uptime.h"
#include "DateRules.h"
#include "Config.h"
#include "Version.h"
#include "VersionRule.h"
#include "StringTools.h"
#include "NTPManager.h"
#include "JewishDateEngine.h"
#include "FileTools.h"
#include "DiagnosticLog.h"
#include "HealthRecord.h"
#include "Display.h"
#include "LogLevel.h"
#include "ImageLibrary.h"
#include "Tunables.h"
#include "Texts.h"
#include "EventsLock.h"
#include "SettingsLock.h"
#include "ClockNvs.h"
#include <LittleFS.h>
#include <algorithm>
#include <ArduinoJson.h>
#include <esp_system.h>
#include <atomic>
#include <mutex>
#include "Problems.h"
#include <functional>
#include <type_traits>
#include <cstdint>

// === TUNABLES ===
static const int    SAMPLE_HEBREW_YEAR    = 5786;   // sample value for a date probe: it and the years either side (complete, deficient, leap)
static const int    SAMPLE_GREGORIAN_YEAR = 2027;   // sample value for a date probe: it and the next (a common and a leap year)
static const size_t TEXT_NOTE_KEY_LIMIT_BYTES  = 80;    // a text note's key is kept only if shorter than this
// ... and its text only if shorter than this: above the longest note the clock writes (a value shown
// up to SHOWN_MAX_BYTES + the kept one up to its field + the sentence, ~480; 400 dropped such a note
// at every read, so it came back as new at every start - 2026-12-11, a code review)
static const size_t TEXT_NOTE_TEXT_LIMIT_BYTES = 1024;
static const int    MINIMUM_HEBREW_YEAR_FOR_GEMATRIA = 5000;   // from this year on an event's year is also written in letters
static const size_t BACKUP_EXTRA_RESERVE_BYTES = 64;    // room kept in the backup text beyond settings and events
// A settings save that failed is tried again (saveConfig(), 2026-12-02): first after this, then
// twice as long each time, at most CFG_RETRY_MAX_MS apart.
static const int64_t CFG_RETRY_FIRST_MS = 60 * 1000;
static const int64_t CFG_RETRY_MAX_MS   = 60 * 60 * 1000;
TUNABLE_SHARED(CFG_RETRY_FIRST_MS)

const char* const CONTENT_TYPE_KEYS[(int)ContentType::COUNT] = {
    "events", "candle", "havdalah", "holiday", "mevarchim",
    "parasha", "omer", "dafyomi", "mishnayomit", "hebrewdate", "gregoriandate", "fast", "prayerswitch"
};

// =============================================================================
// Wi-Fi password encryption
// =============================================================================
//
// The Wi-Fi passwords are stored SCRAMBLED, not encrypted, and that is
// DELIBERATE (the user, confirmed 2026-12-03): XOR with one fixed key that is in
// this public source, so they are never readable at a glance on flash, in
// config.json, a JSON backup or the Excel export - but anyone with a backup and
// this code can recover them. It hides them from casual eyes, nothing more.
//
// Why not a hash or a per-clock key: a backup must restore onto ANOTHER clock
// (a replacement, a factory-new one in setup mode) and that clock must then JOIN
// the network - it needs the password itself, so a hash can't work, and a key
// only this chip knows would make every backup useless anywhere else.
//  • Every clock uses the same key -> backups are portable across clocks.
//  • Restoring a backup in setup mode restores the Wi-Fi at once.
// Don't "fix" this into real encryption without the user's decision.
// decryptPassword() is called only here in Storage (scripts/secret_guard.py
// stops a build that calls it elsewhere).

static const uint8_t WIFI_KEY[16] = {
    0x4A, 0x65, 0x77, 0x69, 0x73, 0x68, 0x43, 0x6C,
    0x6F, 0x63, 0x6B, 0x4B, 0x65, 0x79, 0x21, 0x3F
}; // "JewishClockKey!?"

static void replaceNotes(bool events, std::vector<Storage::TextNote> fresh);   // below, with the texts' list

// The slides' default order - matches the historical hardcoded build order in
// MessageAggregator. A saved order that doesn't name a type (older settings, a
// type added since) gets it where it stands here, after the saved ones.
static const ContentType kDefaultOrder[(int)ContentType::COUNT] = {
    ContentType::Events, ContentType::Candle, ContentType::Havdalah, ContentType::Holiday,
    ContentType::Mevarchim, ContentType::Parasha, ContentType::Omer, ContentType::DafYomi,
    ContentType::MishnaYomit, ContentType::HebrewDate, ContentType::GregorianDate,
    ContentType::Fast, ContentType::PrayerSwitch
};

static String normalizeProjectName(const String& raw) {
    return StringTools::normalize(raw, PROJECT_NAME_DEFAULT);
}

String Storage::encryptPassword(const char* plaintext) {
    String out;
    size_t len = strlen(plaintext);
    char buf[3];
    for (size_t i = 0; i < len; i++) {
        snprintf(buf, sizeof(buf), "%02X",
                 (uint8_t)((uint8_t)plaintext[i] ^ WIFI_KEY[i & 15]));
        out += buf;
    }
    return out;
}

void Storage::decryptPassword(const char* hex, char* out, size_t maxLen) {
    out[0] = '\0';
    size_t hexLen = strlen(hex);
    if (hexLen == 0 || hexLen % 2 != 0) return;
    size_t byteLen = hexLen / 2;
    if (byteLen >= maxLen) byteLen = maxLen - 1;
    char nibbles[3] = {};
    for (size_t i = 0; i < byteLen; i++) {
        nibbles[0] = hex[i * 2];
        nibbles[1] = hex[i * 2 + 1];
        out[i] = (char)((uint8_t)strtol(nibbles, nullptr, 16) ^ WIFI_KEY[i & 15]);
    }
    out[byteLen] = '\0';
}

// =============================================================================
// begin()
// =============================================================================

static const char* s_mountNote = nullptr;
const char* Storage::mountNote() { return s_mountNote; }

bool Storage::begin() {
    // Not begin(true) at once: that erased the flash at the first failed try, without a word.
    if (!LittleFS.begin(false)) {
        if (LittleFS.begin(false)) s_mountNote = Texts::logStorageOpenedOnSecondTry;
        else if (LittleFS.begin(true)) s_mountNote = Texts::logStorageErasedAfterTwoFailedOpens;   // erased, opened empty
        else return false;
    }
    CLOCK_LOGF("Storage", Texts::logFilesystemMountedFreeBytes, (unsigned)freeBytes());

    // Add the new listing logic here
    CLOCK_LOGF("Storage", Texts::logFilesystemListingHeader);
    FileTools::listDirRecursive("/", "");
    CLOCK_LOG("Storage", "--------------------------");

    return true;
}


// =============================================================================
// factoryReset()
// =============================================================================

// Every file and folder under `dir`, folders after their contents.
static void listAll(const String& dir, std::vector<String>& files, std::vector<String>& dirs) {
    File d = LittleFS.open(dir);
    if (!d || !d.isDirectory()) return;
    for (File f = d.openNextFile(); f; f = d.openNextFile()) {
        String p = f.path();
        bool isDir = f.isDirectory();
        f.close();
        if (isDir) { listAll(p, files, dirs); dirs.push_back(p); }
        else files.push_back(p);
    }
}

static bool saveConfigInTurn(const AppConfig& live, String* why, bool keepTrying);   // saveConfig(), below
static bool writeClosingSettings(const std::function<bool()>& write);              // below
static void takeSettingsLostNote();                                                  // below (the NVS note)
static void carryOverUnreadable();                                                   // below
static void forgetSettingsNotes();                                                   // below

void Storage::factoryReset(const AppConfig* keepWifiFrom, bool keepWaitingUpdate) {
    // An event change under way finishes first; one waiting saves nothing after this (2026-12-05: it wrote
    // the old list back over the reset's empty one, and the events were there again after the restart).
    EventsLock::SaveTurn turn;
    EventsLock::closeForReset();
    DiagnosticLog::discardPending();   // lines waiting for the log file go with it
    HealthRecord::discardAll();        // ... and the health record's: its files go with the folder, nothing more is written until the restart
    std::vector<String> files, dirs;
    listAll("/", files, dirs);
    int removed = 0, notRemoved = 0;
    auto waiting = [&](const String& p) { return keepWaitingUpdate && (p == FS_UPDATE_DIR || p.startsWith(String(FS_UPDATE_DIR) + "/")); };
    Problems::forgetAll();   // first: none written again after its file goes
    // The settings file, when its Wi-Fi is kept, is replaced in one step below - not removed first: a power cut
    // in between left the clock without its Wi-Fi (2026-12-11, a code review)
    auto replacedBelow = [&](const String& p) { return keepWifiFrom && p == FS_CONFIG_PATH; };
    // each result counted: "files erased" was said from the absence of an error (2026-12-13, the proxy audit)
    for (const String& p : files) if (isClockDataPath(p) && !waiting(p) && !replacedBelow(p)) (FileTools::remove(p) ? removed : notRemoved)++;
    for (const String& p : dirs)  if (isClockDataPath(p) && !waiting(p)) LittleFS.rmdir(p);
    AppConfig def;
    applyDefaults(def);
    if (keepWifiFrom) {
        StringTools::utf8Copy(def.wifiSSID, keepWifiFrom->wifiSSID);
        StringTools::utf8Copy(def.wifiPassword, keepWifiFrom->wifiPassword);
        for (int i = 0; i < WIFI_NETWORKS - 1; i++) {
            StringTools::utf8Copy(def.extraWifi[i].ssid, keepWifiFrom->extraWifi[i].ssid);
            StringTools::utf8Copy(def.extraWifi[i].password, keepWifiFrom->extraWifi[i].password);
        }
        def.wifiLastNetwork = keepWifiFrom->wifiLastNetwork;
        StringTools::utf8Copy(def.apPassword, keepWifiFrom->apPassword);
        def.setupComplete = keepWifiFrom->setupComplete;
    }
    // ... and no settings save after these until the restart (a waiting one wrote the old settings back)
    String settingsWhy, eventsWhy;
    const bool settingsOk = writeClosingSettings([&] { return saveConfigInTurn(def, &settingsWhy, true); });
    forgetSettingsNotes();   // whatever earlier settings were lost: replaced by these anyway
    EventList none;
    const bool eventsOk = saveEvents(none, FS_EVENTS_PATH, &eventsWhy);
    // The log was among the files removed: this is its first line now - what was done, or what wasn't and why
    if (notRemoved == 0 && settingsOk && eventsOk)
        DiagnosticLog::record("FACTORY", Texts::logFactoryResetFilesErasedDefaultSettingsWritten, FIRMWARE_VERSION, removed);
    else
        DiagnosticLog::record("FACTORY", Texts::logFactoryResetIncomplete, FIRMWARE_VERSION, removed, notRemoved,
                              settingsOk ? Texts::logDone : settingsWhy.c_str(), eventsOk ? Texts::logDone : eventsWhy.c_str());
}

// =============================================================================
// applyDefaults()
// =============================================================================

void Storage::applyDefaults(AppConfig& cfg) {
    memset(&cfg, 0, sizeof(cfg));

    String normalizedName = normalizeProjectName(PROJECT_NAME_DEFAULT);
    StringTools::utf8Copy(cfg.projectName, normalizedName.c_str());
    cfg.wifiSSID[0]     = '\0';
    cfg.wifiPassword[0] = '\0';
    cfg.wifiLastNetwork = -1;

    // Until the first network's place is known (Location.cpp): Jerusalem,
    // the same values loadConfig() falls back to.
    StringTools::utf8Copy(cfg.locationCountry, "Israel");
    StringTools::utf8Copy(cfg.locationCity, "Jerusalem");
    cfg.latitude  = DEFAULT_LATITUDE;
    cfg.longitude = DEFAULT_LONGITUDE;
    StringTools::utf8Copy(cfg.tzid, "Asia/Jerusalem");
    StringTools::utf8Copy(cfg.tzPOSIX, DEFAULT_TZ_POSIX);
    cfg.inIsrael  = DEFAULT_IN_ISRAEL;
    cfg.rolloverMode = ROLLOVER_MODE_DEFAULT;
    memset(cfg.places, 0, sizeof(cfg.places));   // no network's place known yet

    cfg.use24Hour      = true;
    cfg.autoUpdate     = true;
    cfg.updateFeed[0]  = '\0';
    cfg.updateKey[0]   = '\0';
    cfg.updateKeyBy[0] = '\0';
    cfg.mailTo[0] = cfg.mailKey[0] = cfg.mailPending[0] = cfg.mailService[0] = '\0';   // UpdateMail.h
    cfg.mailAskCode = false;
    static_assert(NTP_SERVER_SLOTS == 3, "defaults below: one per slot");
    cfg.ntpServerCount = NTP_SERVER_SLOTS;
    StringTools::utf8Copy(cfg.ntpServers[0], NTP_SERVER_1);
    StringTools::utf8Copy(cfg.ntpServers[1], NTP_SERVER_2);
    StringTools::utf8Copy(cfg.ntpServers[2], NTP_SERVER_3);
    cfg.manualTimeSet  = false;

    StringTools::utf8Copy(cfg.language, LANG_DEFAULT);

    cfg.debugTimeOffset = 0;
    cfg.rotationMode    = ROTATION_MODE_DEFAULT;
    cfg.messageDwellSec = MESSAGE_DWELL_SEC_DEFAULT;
    StringTools::utf8Copy(cfg.messageSeparator, MESSAGE_SEPARATOR_DEFAULT);
    cfg.scrollSpeed     = SCROLL_SPEED_DEFAULT;
    cfg.fontCharGapPx   = FONT_CHAR_GAP_DEFAULT;
    cfg.fontWordGapPx   = FONT_WORD_GAP_DEFAULT;
    cfg.fontWidthScalePct = FONT_WIDTH_SCALE_DEFAULT;

    cfg.brightPct        = BRIGHT_PCT_DEFAULT;
    cfg.useLightSensor   = USE_LIGHT_SENSOR_DEFAULT;
    cfg.nightPct         = NIGHT_PCT_DEFAULT;
    cfg.dayPct           = DAY_PCT_DEFAULT;
    cfg.roomDarkPct      = ROOM_DARK_PCT_DEFAULT;
    cfg.roomLightPct     = ROOM_LIGHT_PCT_DEFAULT;
    cfg.learnRoomLight   = LEARN_ROOM_LIGHT_DEFAULT;

    cfg.showHebrewYear        = false; // Day + month is enough by default; year available as an opt-in
    cfg.showShabbatShalom     = false;
    // Calibration: use the measured physical window defaults (not the old VISIBLE_* values)
    cfg.calibX = DEFAULT_CALIB_X;
    cfg.calibY = DEFAULT_CALIB_Y;
    cfg.calibW = DEFAULT_CALIB_W;
    cfg.calibH = DEFAULT_CALIB_H;
    cfg.calibTearUs = DEFAULT_CALIB_TEAR_US;

    cfg.showRoshChodesh       = true;
    cfg.showFasts             = true;
    cfg.omerMode              = OMER_MODE_DEFAULT;
    cfg.showSpecialShabbat    = true;
    cfg.showLiturgical        = true;
    cfg.showSwitchoverPhrases = true;
    cfg.switchoverWindowDays  = SWITCHOVER_DISPLAY_DAYS;
    cfg.nusach                = NUSACH_DEFAULT;
    cfg.eventDayChange        = EVENT_DAY_CHANGE_DEFAULT;
    cfg.adarYahrzeit          = ADAR_YAHRZEIT_DEFAULT;
    cfg.candleShow    = CANDLE_SHOW_DEFAULT;
    cfg.havdalahShow  = HAVDALAH_SHOW_DEFAULT;
    cfg.fastShow      = FAST_SHOW_DEFAULT;
    cfg.parashaShow   = PARASHA_SHOW_DEFAULT;
    cfg.mevarchimShow = MEVARCHIM_SHOW_DEFAULT;

    // Default order: kDefaultOrder (top of the file); default frequencies match
    // the old individual show* defaults (1 = every round/on, 0 = off).
    for (int i = 0; i < (int)ContentType::COUNT; i++) cfg.contentOrder[i] = (uint8_t)kDefaultOrder[i];
    cfg.contentFrequency[(int)ContentType::Events]      = 1;
    cfg.contentFrequency[(int)ContentType::Candle]      = 1;
    cfg.contentFrequency[(int)ContentType::Havdalah]    = 1;
    cfg.contentFrequency[(int)ContentType::Holiday]     = 1;
    cfg.contentFrequency[(int)ContentType::Mevarchim]   = SHOW_MEVARCHIM_DEFAULT ? 1 : 0;
    cfg.contentFrequency[(int)ContentType::Parasha]     = 1;
    cfg.contentFrequency[(int)ContentType::Omer]        = 1;
    cfg.contentFrequency[(int)ContentType::DafYomi]     = SHOW_DAF_YOMI_DEFAULT ? 1 : 0;
    cfg.contentFrequency[(int)ContentType::MishnaYomit] = SHOW_MISHNA_YOMIT_DEFAULT ? 1 : 0;
    cfg.contentFrequency[(int)ContentType::HebrewDate]  = 1;
    cfg.contentFrequency[(int)ContentType::GregorianDate] = 1;
    cfg.contentFrequency[(int)ContentType::Fast]          = 1;
    cfg.contentFrequency[(int)ContentType::PrayerSwitch]  = 1;

    cfg.pageLock = PAGE_LOCK_OFF;
    cfg.pagePwHash[0] = cfg.pagePwSalt[0] = '\0';
    cfg.screenCode = false;
    cfg.setupComplete      = false;

    StringTools::utf8Copy(cfg.logLevel, "info");
    cfg.logLevelUntil = 0;
    cfg.apPassword[0] = '\0';
}

// =============================================================================
// loadConfig()
// =============================================================================

bool Storage::loadConfig(AppConfig& cfg) {
    takeSettingsLostNote();   // before any save of this start can note a failure of its own
    carryOverUnreadable();
    applyDefaults(cfg);  // Always start from defaults, then overlay saved values

    if (!exists(FS_CONFIG_PATH)) {
        DiagnosticLog::record("Storage", Texts::logNoSettingsFileUsingDefaults);   // in the log for good: on a clock that was set up, a lost file
        return true;
    }
    File f = LittleFS.open(FS_CONFIG_PATH, "r");
    if (!f) {   // moved aside, never written over by the defaults' first save (FileTools::setAside())
        FileTools::setAside(FS_CONFIG_PATH, Texts::answerItCouldNotBeOpened);
        return false;
    }

    FileTools::skipUtf8ByteOrderMark(f);

    JsonDocument doc;
    DeserializationError err = deserializeJson(doc, f);
    f.close();

    if (err) {
        FileTools::setAside(FS_CONFIG_PATH, err.c_str());
        return false;
    }
    // Readable but not settings (a list, a number - edited by hand, another program's): set aside too, never
    // read as "nothing set" and written over (2026-12-11, a code review).
    if (!doc.is<JsonObject>()) {
        FileTools::setAside(FS_CONFIG_PATH, Texts::answerItIsNotTheRightKindOfFile);
        return false;
    }
    // Every text against its limit: too long -> kept as far as its field holds,
    // and a note for the page (Storage.h "Texts read from files and requests").
    std::vector<TextNote> notes = configTextProblems(doc.as<JsonObjectConst>(), nullptr, TextMode::OnClock);

    // Load the obfuscated passwords. If missing, WiFi.begin will fail
    // gracefully and trigger the AP portal where the user can re-enter it.
    for (int i = 0; i < WIFI_NETWORKS; i++) {
        StringTools::utf8Cut(wifiSsidAt(cfg, i), sizeof(cfg.wifiSSID), doc[wifiConfigKey("wifiSSID", i)] | "", sizeof(cfg.wifiSSID) - 1);
        const char* enc = doc[wifiConfigKey("wifiPassword", i)];
        if (enc) decryptPassword(enc, wifiPasswordAt(cfg, i), sizeof(cfg.wifiPassword));
        else     wifiPasswordAt(cfg, i)[0] = '\0';
        // A network with a password that can't be read joins with none (never the value in the log - only its shape)
        size_t encLen = enc ? strlen(enc) : 0;
        if (wifiSsidAt(cfg, i)[0] && enc && (encLen % 2 || strspn(enc, "0123456789abcdefABCDEF") != encLen))
            DiagnosticLog::record("Storage", Texts::logWifiPasswordUnreadableJoiningWithoutOne,
                                  wifiConfigKey("wifiPassword", i).c_str(), (unsigned)encLen, wifiSsidAt(cfg, i));
    }
    cfg.wifiLastNetwork = doc["wifiLastNetwork"] | -1;
    // Never a password in any log, at any level, in any form (the user, 2026-11-17):
    // the "encrypted" one is XOR with a key in the source - readable by anyone.
    if (doc["wifiPassword"].is<const char*>())
        CLOCK_LOGF("Storage", Texts::logWifiCredentialsLoadedForNetwork, (const char*)cfg.wifiSSID);

    String rawProjectName = doc["projectName"] | PROJECT_NAME_DEFAULT;
    StringTools::utf8Copy(cfg.projectName, normalizeProjectName(rawProjectName).c_str());

    StringTools::utf8Copy(cfg.locationCountry, doc["country"] | "Israel");
    StringTools::utf8Copy(cfg.locationCity,    doc["city"]    | "Jerusalem");
    cfg.latitude  = doc["lat"]      | DEFAULT_LATITUDE;
    cfg.longitude = doc["lon"]      | DEFAULT_LONGITUDE;
    StringTools::utf8Copy(cfg.tzid, doc["tzid"] | "Asia/Jerusalem");
    StringTools::utf8Copy(cfg.tzPOSIX, doc["tzPOSIX"] | DEFAULT_TZ_POSIX);
    cfg.rolloverMode = static_cast<RolloverMode>(doc["rolloverMode"] | static_cast<int>(ROLLOVER_MODE_DEFAULT));
    cfg.inIsrael  = doc["inIsrael"] | DEFAULT_IN_ISRAEL;
    // Each network's place: "places": [ {set, confirmed, city, country, lat,
    // lon, tzid, tzPOSIX, offsetSec}, ... ] - one per Wi-Fi slot.
    memset(cfg.places, 0, sizeof(cfg.places));
    JsonArray placesArr = doc["places"];
    for (int i = 0; i < WIFI_NETWORKS && placesArr && i < (int)placesArr.size(); i++) {
        JsonObject o = placesArr[i];
        Place& p = cfg.places[i];
        p.set       = o["set"] | false;
        p.confirmed = o["confirmed"] | false;
        StringTools::utf8Copy(p.city,        o["city"]        | "");
        StringTools::utf8Copy(p.country,     o["country"]     | "");
        StringTools::utf8Copy(p.countryCode, o["countryCode"] | "");
        p.lat = o["lat"] | 0.0f;
        p.lon = o["lon"] | 0.0f;
        StringTools::utf8Copy(p.tzid,    o["tzid"]    | "");
        StringTools::utf8Copy(p.tzPOSIX, o["tzPOSIX"] | "");
        p.offsetSec = o["offsetSec"] | 0;
    }
    cfg.use24Hour = doc["use24Hour"] | true;
    cfg.autoUpdate = doc["autoUpdate"] | true;
    StringTools::utf8Copy(cfg.updateFeed, doc["updateFeed"] | "");
    StringTools::utf8Copy(cfg.updateKey, doc["updateKey"] | "");
    StringTools::utf8Copy(cfg.updateKeyBy, doc["updateKeyBy"] | "");
    StringTools::utf8Copy(cfg.mailTo, doc["mailTo"] | "");
    StringTools::utf8Copy(cfg.mailKey, doc["mailKey"] | "");
    StringTools::utf8Copy(cfg.mailPending, doc["mailPending"] | "");
    StringTools::utf8Copy(cfg.mailService, doc["mailService"] | "");
    cfg.mailAskCode = doc["mailAskCode"] | false;

    cfg.debugTimeOffset = doc["debugTimeOffset"] | (int64_t)0;
    NTPManager::setDebugOffset(cfg.debugTimeOffset);

    // Time servers: a wrong list is left out (clampConfig() then keeps the defaults).
    JsonArrayConst ntpArr = doc["ntpServers"];
    if (ntpArr) {
        String why = readNtpServers(ntpArr, cfg);
        if (why.length()) notes.push_back({"ntpServers", Texts::answerTimeServersInSettingsFileNotUsedBefore + why + Texts::answerTimeServersDefaultsUsedEnterAgainInAdvanced});
    }

    StringTools::utf8Copy(cfg.language, doc["language"] | LANG_DEFAULT);

    cfg.rotationMode    = static_cast<RotationMode>(doc["rotationMode"] | static_cast<int>(ROTATION_MODE_DEFAULT));
    cfg.messageDwellSec = doc["messageDwellSec"] | MESSAGE_DWELL_SEC_DEFAULT;
    StringTools::utf8Copy(cfg.messageSeparator, doc["separator"] | MESSAGE_SEPARATOR_DEFAULT);
    cfg.scrollSpeed     = doc["scrollSpeed"] | SCROLL_SPEED_DEFAULT;
    cfg.fontCharGapPx   = doc["fontCharGapPx"] | FONT_CHAR_GAP_DEFAULT;
    cfg.fontWordGapPx   = doc["fontWordGapPx"] | FONT_WORD_GAP_DEFAULT;
    cfg.fontWidthScalePct = doc["fontWidthScalePct"] | FONT_WIDTH_SCALE_DEFAULT;

    cfg.brightPct        = doc["brightPct"]        | BRIGHT_PCT_DEFAULT;
    cfg.useLightSensor   = doc["useLightSensor"]   | USE_LIGHT_SENSOR_DEFAULT;
    cfg.nightPct         = doc["nightPct"]         | NIGHT_PCT_DEFAULT;
    cfg.dayPct           = doc["dayPct"]           | DAY_PCT_DEFAULT;
    cfg.roomDarkPct      = doc["roomDarkPct"]      | ROOM_DARK_PCT_DEFAULT;
    cfg.roomLightPct     = doc["roomLightPct"]     | ROOM_LIGHT_PCT_DEFAULT;
    cfg.learnRoomLight   = doc["learnRoomLight"]   | LEARN_ROOM_LIGHT_DEFAULT;

    cfg.showHebrewYear        = doc["showHebrewYear"]      | false;
    cfg.showShabbatShalom     = doc["showShabbatShalom"]  | false;
    cfg.calibX = doc["calibX"] | DEFAULT_CALIB_X;
    cfg.calibY = doc["calibY"] | DEFAULT_CALIB_Y;
    cfg.calibW = doc["calibW"] | DEFAULT_CALIB_W;
    cfg.calibH = doc["calibH"] | DEFAULT_CALIB_H;
    cfg.calibTearUs = doc["calibTearUs"] | DEFAULT_CALIB_TEAR_US;

    cfg.showRoshChodesh       = doc["showRoshChodesh"]    | true;
    cfg.showFasts             = doc["showFasts"]          | true;
    cfg.omerMode              = static_cast<OmerMode>(doc["omerMode"] | static_cast<int>(OMER_MODE_DEFAULT));
    cfg.showSpecialShabbat    = doc["showSpecialShabbat"] | true;
    cfg.showLiturgical        = doc["showLiturgical"]     | true;
    cfg.showSwitchoverPhrases = doc["showSwitchover"]     | true;
    cfg.nusach                = doc["nusach"].as<int>() == 1 ? Nusach::Sefard : Nusach::Ashkenaz;
    cfg.eventDayChange        = doc["eventDayChange"].as<int>() == 1 ? EventDayChange::Midnight : EventDayChange::WithHebrewDay;
    cfg.adarYahrzeit          = adarYahrzeitOf(doc["adarYahrzeit"] | static_cast<int>(ADAR_YAHRZEIT_DEFAULT));
    cfg.candleShow    = CANDLE_SHOW_DEFAULT;      // keys missing (files before 2026-11-08): as it always was
    cfg.havdalahShow  = HAVDALAH_SHOW_DEFAULT;
    cfg.fastShow      = FAST_SHOW_DEFAULT;
    cfg.parashaShow   = PARASHA_SHOW_DEFAULT;
    cfg.mevarchimShow = MEVARCHIM_SHOW_DEFAULT;
    readShowWindows(doc.as<JsonVariantConst>(), cfg);
    cfg.switchoverWindowDays  = doc["prayerSwitchDays"]   | SWITCHOVER_DISPLAY_DAYS;   // new key (2026-10-17): the old "switchoverDays" was an unused setting whose saved 0 meant something else

    // Order is a list of type keys, frequency a key->int map. Either one
    // missing (or a type the saved lists don't mention) keeps the
    // applyDefaults() value.
    readContent(doc.as<JsonVariantConst>(), cfg);
    // Hiding the Omer is its content row's "Off" since 2026-10-19 (the
    // wording choice moved into that row, without an Off of its own): an old
    // omerMode Off becomes exactly that, with the default wording.
    if (cfg.omerMode == OmerMode::Off) {
        cfg.contentFrequency[(int)ContentType::Omer] = 0;
        cfg.omerMode = OMER_MODE_DEFAULT;
    }

    // Access.h. An unknown pageLock, or "own" with a hash that can't be one: "own" all the same - nobody can log
    // in then, and the screen code ("Forgot the password") turns it off. Never "off" by a broken file.
    {
        String lock = doc["pageLock"] | "off";
        cfg.pageLock = lock == "off" ? PAGE_LOCK_OFF : lock == "ap" ? PAGE_LOCK_AP : PAGE_LOCK_OWN;
        StringTools::utf8Copy(cfg.pagePwHash, doc["pagePwHash"] | "");
        StringTools::utf8Copy(cfg.pagePwSalt, doc["pagePwSalt"] | "");
        if (cfg.pageLock == PAGE_LOCK_OWN && (strlen(cfg.pagePwHash) != 64 || strlen(cfg.pagePwSalt) != 32))
            DiagnosticLog::record("Storage", Texts::logPagePasswordHashInvalidNobodyCanLogIn);
        cfg.screenCode = doc["screenCode"] | false;
    }
    cfg.setupComplete = doc["setupComplete"] | false;

    StringTools::utf8Copy(cfg.logLevel, doc["logLevel"] | "info");
    cfg.logLevelUntil = doc["logLevelUntil"] | (int64_t)0;
    StringTools::utf8Copy(cfg.apPassword, doc["apPassword"] | "");

    String corrected;
    if (clampConfig(cfg, &corrected)) DiagnosticLog::record("Storage", Texts::logSettingsOutsideLimitsCorrected, corrected.c_str());
    replaceNotes(false, notes);
    CLOCK_LOGF("Storage", Texts::logSettingsLoadedOk);
    return true;
}

// The five show windows (Config.h ShowSpan): key prefix, setting, default,
// the "from" choices that slide offers.
struct ShowKey { const char* name; ShowSpan AppConfig::* field; ShowSpan def; unsigned fromChoices; };
static const ShowKey SHOW_KEYS[] = {
    { "candle",    &AppConfig::candleShow,    CANDLE_SHOW_DEFAULT,    SHOW_FROM_TIMED },
    { "havdalah",  &AppConfig::havdalahShow,  HAVDALAH_SHOW_DEFAULT,  SHOW_FROM_TIMED },
    { "fast",      &AppConfig::fastShow,      FAST_SHOW_DEFAULT,      SHOW_FROM_TIMED },
    { "parasha",   &AppConfig::parashaShow,   PARASHA_SHOW_DEFAULT,   SHOW_FROM_PARASHA },
    { "mevarchim", &AppConfig::mevarchimShow, MEVARCHIM_SHOW_DEFAULT, SHOW_FROM_MEVARCHIM },
};

void Storage::readShowWindows(JsonVariantConst doc, AppConfig& cfg) {
    char key[24];
    for (const ShowKey& k : SHOW_KEYS) {
        ShowSpan& w = cfg.*k.field;
        snprintf(key, sizeof(key), "%sFrom", k.name);
        if (doc[key].is<int>()) w.from = static_cast<ShowFrom>(doc[key].as<int>());
        snprintf(key, sizeof(key), "%sUntil", k.name);
        if (doc[key].is<int>()) w.until = static_cast<ShowUntil>(doc[key].as<int>());
        snprintf(key, sizeof(key), "%sTomorrow", k.name);
        if (doc[key].is<bool>()) w.tomorrow = doc[key].as<bool>();
    }
}

// The slides' order and frequencies (keys "contentOrder", "contentFrequency"),
// each only if present - config.json, a settings change, an import. The order
// is always every type exactly once (2026-11-14: it used to be filled slot by
// slot - an unknown or repeated name, or a list without a type, could show one
// slide twice a round and drop another for good): the listed ones in their
// order, unknown names and repeats skipped, then the missing ones as in
// kDefaultOrder.
void Storage::readContent(JsonVariantConst doc, AppConfig& cfg) {
    if (doc["contentOrder"].is<JsonArrayConst>()) {
        bool have[(int)ContentType::COUNT] = {};
        int n = 0;
        auto put = [&](int t) { if (!have[t]) { have[t] = true; cfg.contentOrder[n++] = (uint8_t)t; } };
        for (JsonVariantConst v : doc["contentOrder"].as<JsonArrayConst>()) {
            const char* key = v.as<const char*>();
            for (int t = 0; key && t < (int)ContentType::COUNT; t++)
                if (strcmp(key, CONTENT_TYPE_KEYS[t]) == 0) { put(t); break; }
        }
        for (ContentType t : kDefaultOrder) put((int)t);
    }
    JsonObjectConst freq = doc["contentFrequency"];
    for (int t = 0; freq && t < (int)ContentType::COUNT; t++)
        if (freq[CONTENT_TYPE_KEYS[t]].is<int>())   // into the byte without wrapping (256 was 0 = Off); its range: clampConfig()
            cfg.contentFrequency[t] = (uint8_t)clampTo({ 0, UINT8_MAX }, freq[CONTENT_TYPE_KEYS[t]].as<long>());
}

void Storage::writeShowWindows(JsonObject doc, const AppConfig& cfg) {
    char key[24];
    for (const ShowKey& k : SHOW_KEYS) {
        const ShowSpan& w = cfg.*k.field;
        snprintf(key, sizeof(key), "%sFrom", k.name);     doc[key] = static_cast<int>(w.from);
        snprintf(key, sizeof(key), "%sUntil", k.name);    doc[key] = static_cast<int>(w.until);
        snprintf(key, sizeof(key), "%sTomorrow", k.name); doc[key] = w.tomorrow;
    }
}

// A choice the slide doesn't offer goes back to its default.
static bool clampShowWindows(AppConfig& cfg) {
    bool moved = false;
    for (const ShowKey& k : SHOW_KEYS) {
        ShowSpan& w = cfg.*k.field;
        int f = static_cast<int>(w.from), u = static_cast<int>(w.until);
        if (f < 0 || f > 31 || !(k.fromChoices & (1u << f))) { w.from = k.def.from; moved = true; }
        if (u != (int)ShowUntil::AtTime && u != (int)ShowUntil::Midnight) { w.until = k.def.until; moved = true; }
    }
    return moved;
}

String Storage::readNtpServers(JsonArrayConst list, AppConfig& cfg) {
    if ((int)list.size() > NTP_SERVER_SLOTS) return Texts::answerMoreThanBeforeCount + String(NTP_SERVER_SLOTS) + Texts::answerTimeServersAfterCount;
    char got[NTP_SERVER_SLOTS][NTP_SERVER_MAX_CHARS + 1] = {};
    int n = 0;
    bool any = false;
    for (JsonVariantConst v : list) {
        String s = v.is<const char*>() ? String(v.as<const char*>()) : String();
        s.trim();
        if (s.length() && !NTPManager::serverNameValid(s.c_str()))
            return Texts::fill(Texts::answerTimeServerNameInvalid, s, String(NTP_SERVER_MAX_CHARS));
        StringTools::utf8Copy(got[n++], s.c_str());
        any |= s.length() > 0;
    }
    // Before 2026-11-13 the list had one entry (the page's only box): the slots
    // it never had get the defaults not already in it - a fallback for clocks
    // updated from 2.1.x.
    const char* defs[] = { NTP_SERVER_1, NTP_SERVER_2, NTP_SERVER_3 };
    for (int i = n, d = 0; i < NTP_SERVER_SLOTS; i++) {
        for (; d < 3 && !got[i][0]; d++) {
            bool have = false;
            for (int j = 0; j < i; j++) have |= strcasecmp(got[j], defs[d]) == 0;
            if (!have) StringTools::utf8Copy(got[i], defs[d]);
        }
        any |= got[i][0] != '\0';
    }
    if (!any) return Texts::answerAtLeastOneTimeServerNeeded;
    memcpy(cfg.ntpServers, got, sizeof(got));
    cfg.ntpServerCount = NTP_SERVER_SLOTS;
    return "";
}

bool Storage::clampConfig(AppConfig& cfg, String* what) {
    bool moved = false;
    // what: each correction, "name a -> b" (2026-12-02: the log said only "a value was corrected").
    // A password: its name only, never its value.
    auto said = [&](const char* name, const String& from, const String& to) {
        moved = true;
        if (!what) return;
        if (what->length()) *what += ", ";
        *what += name;
        if (from.length()) *what += " " + from + " -> " + to;
        else if (to.length()) *what += ": " + to;
    };
    auto fix = [&](int& v, IntRange r, const char* name) {
        int c = v < r.lo ? r.lo : v > r.hi ? r.hi : v;
        if (c != v) said(name, String(v), String(c));
        v = c;
    };
    auto fixf = [&](float& v, IntRange r, const char* name) {
        float c = v < r.lo ? r.lo : v > r.hi ? r.hi : v;
        if (c != v) said(name, String(v, 1), String(c, 1));
        v = c;
    };
    fix(cfg.brightPct, PERCENT_RANGE, "brightPct");
    fixf(cfg.nightPct, PERCENT_RANGE, "nightPct"); fixf(cfg.dayPct, PERCENT_RANGE, "dayPct");
    fixf(cfg.roomDarkPct, PERCENT_RANGE, "roomDarkPct"); fixf(cfg.roomLightPct, PERCENT_RANGE, "roomLightPct");
    fix(cfg.messageDwellSec, MESSAGE_DWELL_SEC_RANGE, "messageDwellSec");
    fix(cfg.scrollSpeed, SCROLL_SPEED_RANGE, "scrollSpeed");
    fix(cfg.fontCharGapPx, FONT_CHAR_GAP_RANGE, "fontCharGapPx");
    fix(cfg.fontWordGapPx, FONT_WORD_GAP_RANGE, "fontWordGapPx");
    fix(cfg.fontWidthScalePct, FONT_WIDTH_SCALE_RANGE, "fontWidthScalePct");
    // The window: its size kept, its place moved so all of it is on the
    // screen (shrinking it instead lost the size for good when the place
    // moved back).
    fix(cfg.calibW, CALIB_W_RANGE, "calibW");
    fix(cfg.calibH, CALIB_H_RANGE, "calibH");
    fix(cfg.calibX, { CALIB_X_RANGE.lo, std::min(CALIB_X_RANGE.hi, (int)TFT_WIDTH - cfg.calibW) }, "calibX");
    fix(cfg.calibY, { CALIB_Y_RANGE.lo, std::min(CALIB_Y_RANGE.hi, (int)TFT_HEIGHT - cfg.calibH) }, "calibY");
    fix(cfg.calibTearUs, CALIB_TEAR_US_RANGE, "calibTearUs");
    fix(cfg.switchoverWindowDays, PRAYER_SWITCH_DAYS_RANGE, "switchoverWindowDays");
    if (clampShowWindows(cfg)) said(Texts::answerAShowWindow, "", "");
    for (int t = 0; t < (int)ContentType::COUNT; t++) {
        int f = cfg.contentFrequency[t];
        fix(f, CONTENT_FREQUENCY_RANGE, "contentFrequency");
        cfg.contentFrequency[t] = (uint8_t)f;
    }
    if (cfg.debugTimeOffset < -DEBUG_TIME_OFFSET_MAX_S || cfg.debugTimeOffset > DEBUG_TIME_OFFSET_MAX_S) {
        said("debugTimeOffset", String((long long)cfg.debugTimeOffset), "0");
        cfg.debugTimeOffset = 0;   // real time
    }
    // A place not on Earth (an older version's file or one edited by hand): the active one -> the default
    // place; a network's -> not known, so the network's place is looked up again (Location.h).
    if (!coordinatesValid(cfg.latitude, cfg.longitude)) {
        said("lat", String(cfg.latitude, 4), String(DEFAULT_LATITUDE, 4));
        said("lon", String(cfg.longitude, 4), String(DEFAULT_LONGITUDE, 4));
        cfg.latitude = DEFAULT_LATITUDE; cfg.longitude = DEFAULT_LONGITUDE;
    }
    for (int i = 0; i < WIFI_NETWORKS; i++) {
        Place& p = cfg.places[i];
        if (!p.set || coordinatesValid(p.lat, p.lon)) continue;
        said("places", "", Texts::fill(Texts::answerPlaceNotOnEarthLookedUpAgain, String(i + 1), String(p.lat, 4), String(p.lon, 4)));
        p = Place{};
    }
    // Time servers: a name the clock can't use is dropped; none left -> the defaults.
    bool anyNtp = false;
    for (int i = 0; i < NTP_SERVER_SLOTS; i++) {
        if (cfg.ntpServers[i][0] && !NTPManager::serverNameValid(cfg.ntpServers[i])) {
            said(Texts::answerTimeServerSingular, String("\"") + cfg.ntpServers[i] + "\"", "none");
            cfg.ntpServers[i][0] = '\0';
        }
        anyNtp |= cfg.ntpServers[i][0] != '\0';
    }
    if (!anyNtp) {
        StringTools::utf8Copy(cfg.ntpServers[0], NTP_SERVER_1);
        StringTools::utf8Copy(cfg.ntpServers[1], NTP_SERVER_2);
        StringTools::utf8Copy(cfg.ntpServers[2], NTP_SERVER_3);
        said(Texts::answerTimeServersPlural, "none", Texts::answerTheDefaults);
    }
    cfg.ntpServerCount = NTP_SERVER_SLOTS;
    // Texts (LIMITS): one longer than the limit can only come from an older
    // version or a file edited by hand. It is kept as it is - never shortened
    // behind the family's back; the page shows it and asks for a shorter one
    // (index.html checkKeptTexts()). Only a letter an older version's fixed-size
    // copy left half-written at the end is dropped (broken text, not shorter text).
    using StringTools::utf8Copy;
    if (utf8Copy(cfg.projectName, cfg.projectName)) said(Texts::answerProjectNameBrokenLastLetterDropped, "", "");
    if (utf8Copy(cfg.messageSeparator, cfg.messageSeparator)) said(Texts::answerMessageSeparatorBrokenLastLetterDropped, "", "");
    for (int i = 0; i < WIFI_NETWORKS; i++) {
        if (StringTools::utf8Cut(wifiSsidAt(cfg, i), sizeof(cfg.wifiSSID), wifiSsidAt(cfg, i), sizeof(cfg.wifiSSID) - 1))
            said(wifiConfigKey("wifiSSID", i).c_str(), "", Texts::answerBrokenLastLetterDropped);
        if (StringTools::utf8Cut(wifiPasswordAt(cfg, i), sizeof(cfg.wifiPassword), wifiPasswordAt(cfg, i), sizeof(cfg.wifiPassword) - 1))
            said(wifiConfigKey("wifiPassword", i).c_str(), "", Texts::answerBrokenLastLetterDropped);
    }
    return moved;
}

// "a Hebrew letter counts as two" - how the limits are told everywhere: bytes of UTF-8.
String Storage::textLimitText(int maxBytes, bool hebrew) {
    return hebrew ? Texts::fill(Texts::answerAtMostCharactersAndHebrewCount, String(maxBytes), String(maxBytes / 2)) : Texts::fill(Texts::answerAtMostCharacters, String(maxBytes));
}

// ─── Texts: one list of every text the clock takes in, and its limit ─────────
// (Storage.h "Texts read from files and requests").
namespace {
enum class Kind : uint8_t { Plain, Hebrew, Letters, Secret };

// A long value shown in a message: whole letters, at most this many bytes.
static constexpr size_t SHOWN_MAX_BYTES = 200;

String shown(const char* v) {
    char buf[SHOWN_MAX_BYTES + 1];
    bool cut = StringTools::utf8Cut(buf, sizeof(buf), v, SHOWN_MAX_BYTES);
    return String(buf) + (cut ? "..." : "");
}

String limitWords(int limit, Kind k) {
    if (k == Kind::Letters) return Texts::fill(Texts::answerAtMostLettersAndDigits, String(limit));
    return Storage::textLimitText(limit, k == Kind::Hebrew);
}

struct Checker {
    Storage::TextMode mode;
    std::vector<Storage::TextNote>& out;
    // One text. len: its length in bytes (a password in a file is stored as hex:
    // twice its length). now: what the clock keeps for it (Change mode: equal ->
    // not new input, passes). field: the member's size - what OnClock keeps.
    void text(const String& key, const String& what, const char* val, int limit, size_t field, Kind kind,
              const char* hint, const char* now = nullptr, size_t len = SIZE_MAX) {
        if (!val) return;
        if (len == SIZE_MAX) len = strlen(val);
        if ((int)len <= limit) return;
        if (mode == Storage::TextMode::Change && now && strcmp(val, now) == 0) return;
        String t = Texts::fill(Texts::answerFieldTooLong, kind != Kind::Secret ? what + " \"" + shown(val) + "\"" : what, limitWords(limit, kind));
        if (mode == Storage::TextMode::OnClock) {
            if (kind != Kind::Secret && len > field - 1) {
                char kept[129];
                StringTools::utf8Cut(kept, sizeof(kept), val, std::min(field - 1, sizeof(kept) - 1));
                t += Texts::fill(Texts::answerClockUsesNameMeanwhile, String(kept));
            }
            if (hint) t += String(" ") + hint;
        }
        out.push_back({key, t});
    }
};

const char* HINT_WIFI  = Texts::answerEnterShorterOneAndPressSaveWifi;
const char* HINT_PLACE = Texts::answerChoosePlaceAgainChangePlace;
const char* HINT_FILE  = Texts::answerImportSettingsWithValidOne;
}  // namespace

String Storage::apPasswordProblem(const char* pw) {
    if (!pw) pw = "";
    size_t n = strlen(pw);
    if (!StringTools::asciiPlain(pw)) return Texts::answerOnlyPlainEnglishCharactersAllowed;
    if ((int)n < AP_PASSWORD_MIN_CHARS) return Texts::fill(Texts::answerAtLeastCharacters, String(AP_PASSWORD_MIN_CHARS));
    if ((int)n > AP_PASSWORD_MAX_CHARS) return Texts::fill(Texts::answerAtMostCharacters, String(AP_PASSWORD_MAX_CHARS));
    return "";
}

std::vector<Storage::TextNote> Storage::configTextProblems(JsonObjectConst doc, const AppConfig* cur, TextMode mode) {
    std::vector<TextNote> out;
    if (doc.isNull()) return out;
    Checker c{mode, out};
    if (doc["projectName"].is<const char*>()) {   // kept as letters and digits only
        // Typed or imported with none at all (Hebrew only, signs only, empty): refused - the name would become the
        // default one, and "Saved" would be said for a name that was not saved as typed (2026-12-20)
        if (mode != TextMode::OnClock && StringTools::normalize(doc["projectName"].as<const char*>(), "").isEmpty())
            out.push_back({"projectName", Texts::fill(Texts::answerClockNameNeedsEnglishLetterOrDigit, Texts::answerLabelClockName)});
        String n = StringTools::normalize(doc["projectName"].as<const char*>(), PROJECT_NAME_DEFAULT);
        c.text("projectName", Texts::answerLabelClockName, n.c_str(), PROJECT_NAME_MAX_CHARS, sizeof(AppConfig::projectName), Kind::Letters,
               HINT_WIFI, cur ? cur->projectName : nullptr);
    }
    // Wi-Fi names and passwords: plain characters only (StringTools::asciiPlain, the user 2026-11-21) -
    // typed or imported: refused; already in the clock's files (an older version took them): kept, said.
    auto notPlain = [&](const String& key, const String& label, const char* v, const char* now) {
        if (!v || StringTools::asciiPlain(v)) return;
        if (now && strcmp(v, now) == 0 && mode == TextMode::Change) return;   // unchanged: not new input
        String t = Texts::fill(Texts::answerWifiNetworkFieldOnlyPlainCharacters, label) + ".";
        if (mode == TextMode::OnClock) t += String(" ") + HINT_WIFI;
        out.push_back({key, t});
    };
    for (int i = 0; i < WIFI_NETWORKS; i++) {
        c.text(wifiConfigKey("wifiSSID", i), Texts::fill(Texts::answerLabelNetworkName, String(i + 1)), doc[wifiConfigKey("wifiSSID", i)], WIFI_SSID_MAX_BYTES,
               sizeof(AppConfig::wifiSSID), Kind::Plain, HINT_WIFI, cur ? wifiSsidAt(*cur, i) : nullptr);
        notPlain(wifiConfigKey("wifiSSID", i), Texts::fill(Texts::answerLabelNetworkName, String(i + 1)), doc[wifiConfigKey("wifiSSID", i)],
                 cur ? wifiSsidAt(*cur, i) : nullptr);
        // A password: in a file, encrypted (hex, two digits a character); in a
        // change, as typed ("********" = unchanged).
        const char* p = doc[wifiConfigKey("wifiPassword", i)];
        if (p && strcmp(p, "********") != 0 && mode == TextMode::Change)   // as typed (in a file: encrypted)
            notPlain(wifiConfigKey("wifiPassword", i), Texts::fill(Texts::answerLabelNetworkPassword, String(i + 1)), p, nullptr);
        if (p && strcmp(p, "********") != 0)
            c.text(wifiConfigKey("wifiPassword", i), Texts::fill(Texts::answerLabelNetworkPassword, String(i + 1)), p, WIFI_PASSWORD_MAX_CHARS, sizeof(AppConfig::wifiPassword),
                   Kind::Secret, Texts::answerEnterItAgainAndPressSaveWifi, nullptr, mode == TextMode::Change ? strlen(p) : strlen(p) / 2);
    }
    c.text("separator", Texts::answerLabelSeparator, doc["separator"], SEPARATOR_MAX_BYTES, sizeof(AppConfig::messageSeparator), Kind::Hebrew,
           HINT_FILE, cur ? cur->messageSeparator : nullptr);
    // Texts without a limit of their own: what their field holds.
    c.text("country",  "Country",   doc["country"],  sizeof(AppConfig::locationCountry) - 1, sizeof(AppConfig::locationCountry), Kind::Hebrew, HINT_PLACE);
    c.text("city",     "City",      doc["city"],     sizeof(AppConfig::locationCity) - 1,    sizeof(AppConfig::locationCity),    Kind::Hebrew, HINT_PLACE);
    c.text("tzid",     Texts::answerFieldNameTimeZone, doc["tzid"],     sizeof(AppConfig::tzid) - 1,            sizeof(AppConfig::tzid),            Kind::Plain,  HINT_PLACE);
    c.text("tzPOSIX",  Texts::answerFieldNameTimeZoneRule, doc["tzPOSIX"], sizeof(AppConfig::tzPOSIX) - 1,     sizeof(AppConfig::tzPOSIX),         Kind::Plain,  HINT_PLACE);
    c.text("language", "Language",  doc["language"], sizeof(AppConfig::language) - 1,        sizeof(AppConfig::language),        Kind::Plain,  HINT_FILE);
    c.text("logLevel", Texts::answerFieldNameLogLevel, doc["logLevel"], sizeof(AppConfig::logLevel) - 1,        sizeof(AppConfig::logLevel),        Kind::Plain,  HINT_FILE);
    c.text("pageLock", Texts::answerFieldNamePagePasswordKind, doc["pageLock"], 3, 4, Kind::Plain, HINT_FILE);
    c.text("pagePwHash", Texts::answerFieldNamePagePassword, doc["pagePwHash"], sizeof(AppConfig::pagePwHash) - 1, sizeof(AppConfig::pagePwHash), Kind::Secret, HINT_FILE);
    c.text("pagePwSalt", Texts::answerFieldNamePagePasswordSalt, doc["pagePwSalt"], sizeof(AppConfig::pagePwSalt) - 1, sizeof(AppConfig::pagePwSalt), Kind::Plain, HINT_FILE);
    c.text("apPassword", Texts::answerFieldNameClocksOwnWifiPassword, doc["apPassword"], AP_PASSWORD_MAX_CHARS, sizeof(AppConfig::apPassword), Kind::Secret, nullptr);
    c.text("updateFeed", Texts::answerFieldNameUpdateFeed, doc["updateFeed"], sizeof(AppConfig::updateFeed) - 1, sizeof(AppConfig::updateFeed), Kind::Plain, HINT_FILE);
    c.text("updateKey", Texts::answerFieldNameUpdateKey, doc["updateKey"], sizeof(AppConfig::updateKey) - 1, sizeof(AppConfig::updateKey), Kind::Plain, nullptr);
    c.text("updateKeyBy", Texts::answerFieldNameUpdateKeyVersion, doc["updateKeyBy"], sizeof(AppConfig::updateKeyBy) - 1, sizeof(AppConfig::updateKeyBy), Kind::Plain, nullptr);
    c.text("mailTo", Texts::answerFieldNameUpdateEmailsAddress, doc["mailTo"], MAIL_ADDRESS_MAX_CHARS, sizeof(AppConfig::mailTo), Kind::Plain, HINT_FILE);
    c.text("mailPending", Texts::answerFieldNameUpdateEmailsAddressWaitingForCode, doc["mailPending"], MAIL_ADDRESS_MAX_CHARS, sizeof(AppConfig::mailPending), Kind::Plain, HINT_FILE);
    c.text("mailKey", Texts::answerFieldNameUpdateEmailsKey, doc["mailKey"], sizeof(AppConfig::mailKey) - 1, sizeof(AppConfig::mailKey), Kind::Secret, HINT_FILE);
    c.text("mailService", Texts::answerFieldNameUpdateEmailsService, doc["mailService"], sizeof(AppConfig::mailService) - 1, sizeof(AppConfig::mailService), Kind::Plain, HINT_FILE);
    JsonArrayConst places = doc["places"];
    for (int i = 0; places && i < WIFI_NETWORKS && i < (int)places.size(); i++) {
        JsonObjectConst o = places[i];
        String key = "places." + String(i + 1), net = Texts::answerFieldNameNetworkWordBeforeName + String(i + 1) + Texts::answerFieldNameNetworkPlaceSeparator;
        c.text(key, net + "city",    o["city"],    sizeof(Place::city) - 1,    sizeof(Place::city),    Kind::Hebrew, HINT_PLACE);
        c.text(key, net + "country", o["country"], sizeof(Place::country) - 1, sizeof(Place::country), Kind::Hebrew, HINT_PLACE);
        c.text(key, net + Texts::answerFieldNameNetworkTimeZone, o["tzid"],  sizeof(Place::tzid) - 1,    sizeof(Place::tzid),    Kind::Plain,  HINT_PLACE);
        c.text(key, net + Texts::answerFieldNameNetworkTimeZoneRule, o["tzPOSIX"], sizeof(Place::tzPOSIX) - 1, sizeof(Place::tzPOSIX), Kind::Plain, HINT_PLACE);
    }
    return out;
}

void Storage::eventProblems(JsonObjectConst ev, int number, TextMode mode, std::vector<TextNote>& out) {
    Checker c{mode, out};
    const char* name = ev["name"] | "";
    String key = "event:" + String(ev["id"] | "");
    String who = number ? Texts::fill(Texts::answerLabelEventNumbered, String(number)) : String(Texts::answerLabelEvent);
    const char* hint = Texts::answerOpenEventAndCorrectIt;
    c.text(key, Texts::fill(Texts::answerLabelEventName, who), name, EVENT_NAME_MAX_BYTES, sizeof(PersonalEvent::name), Kind::Hebrew, hint);
    who += " (" + shown(name) + ")";
    c.text(key, who + Texts::answerFieldNameEventIconSuffix,    ev["icon"],      sizeof(PersonalEvent::icon) - 1,      sizeof(PersonalEvent::icon),      Kind::Plain, hint);
    c.text(key, who + Texts::answerFieldNameEventTypeSuffix,    ev["type"],      sizeof(PersonalEvent::type) - 1,      sizeof(PersonalEvent::type),      Kind::Plain, hint);
    c.text(key, who + Texts::answerFieldNameEventIdSuffix,      ev["id"],        sizeof(PersonalEvent::id) - 1,        sizeof(PersonalEvent::id),        Kind::Plain, nullptr);
    c.text(key, who + Texts::answerFieldNameEventPictureSuffix, ev["image"],     sizeof(PersonalEvent::image) - 1,     sizeof(PersonalEvent::image),     Kind::Plain, nullptr);
    c.text(key, who + Texts::answerFieldNameEventOwnIconSuffix, ev["iconImage"], sizeof(PersonalEvent::iconImage) - 1, sizeof(PersonalEvent::iconImage), Kind::Plain, nullptr);
    // Its dates (2026-11-14): every way in (typed, imported, restored, the
    // clock's own file) - DateRules says what a date may be, Config.h LIMITS
    // the years. In the clock's own file: the date is dropped when read
    // (eventFromJson()), the event then incomplete until it's fixed.
    auto say = [&](const String& what, const char side, const char* fields) {
        String t = who + ": " + what + ".";
        if (mode == TextMode::OnClock) t += String(" ") + hint;
        String f;   // "d y" -> "gD gY"
        for (const char* p = fields; *p; p++)
            if (*p != ' ') f += String(f.length() ? " " : "") + side + StringTools::asciiToUpper(*p);
        out.push_back({key, t, f, what});
    };
    EventDate d = eventDateOf(ev);
    const char* fields = "";
    if (d.gY && !inRange(EVENT_GREG_YEAR_RANGE, d.gY))
        say(Texts::fill(Texts::answerGregorianYearOutOfRange, String(d.gY), Texts::fill(Texts::answerYearRange, String(EVENT_GREG_YEAR_RANGE.lo), String(EVENT_GREG_YEAR_RANGE.hi))), 'g', "y");
    else if (d.gD || d.gM) {
        String p = DateRules::gregorianProblem(d.gY, d.gM, d.gD, &fields);
        if (p.length()) say(p, 'g', fields);
    }
    if (d.jY && !inRange(EVENT_HEB_YEAR_RANGE, d.jY))
        say(Texts::fill(Texts::answerHebrewYearOutOfRange, String(d.jY), Texts::fill(Texts::answerYearRange, String(EVENT_HEB_YEAR_RANGE.lo), String(EVENT_HEB_YEAR_RANGE.hi))), 'j', "y");
    else if (d.jD || d.jM) {
        String p = DateRules::hebrewProblem(d.jY, d.jM, d.jD, &fields, d.adarA);
        if (p.length()) say(p, 'j', fields);
        else if (d.jD && d.jM) {
            // A real date the anniversary rules still can't place on a day (never expected:
            // the user, 2026-11-14 - if it happens, the user hears it now, not the log):
            // tried in a complete, a deficient and a leap year (Cheshvan / Kislev 30 or 29,
            // one Adar or two).
            const bool yahrzeit = strcmp(ev["type"] | "", "yahrzeit") == 0;
            for (int y : {SAMPLE_HEBREW_YEAR - 1, SAMPLE_HEBREW_YEAR, SAMPLE_HEBREW_YEAR + 1}) {
                HebrewDate o = {d.jY, d.jM, d.jD, d.adarA};
                bool none = false;
                for (bool inAdarB : {false, true})   // both customs (AdarYahrzeit)
                    none |= (yahrzeit ? JewishDateEngine::resolveYahrzeit(y, o, inAdarB) : JewishDateEngine::resolveBirthdayOrAnniversary(y, o)).month == 0;
                if (none) { say(Texts::fill(Texts::answerDateRulesFoundNoDayReportThis, String(y)), 'j', "d m"); break; }
            }
        }
    }
    if (d.gD && d.gM && !(d.gY && !inRange(EVENT_GREG_YEAR_RANGE, d.gY)) && DateRules::gregorianProblem(d.gY, d.gM, d.gD).length() == 0)
        for (int y : {SAMPLE_GREGORIAN_YEAR, SAMPLE_GREGORIAN_YEAR + 1})   // a common and a leap year
            if (DateRules::resolveGregorian(y, d.gM, d.gD) == DateRules::RESOLVE_NONE) {
                say(Texts::answerDateRulesFoundNoDayBeforeYear + String(y) + Texts::answerPleaseReportThisSuffix, 'g', "d m");
                break;
            }
}

String Storage::joinTexts(const std::vector<TextNote>& list) {
    String s;
    for (const TextNote& n : list) s += (s.length() ? "\n" : "") + n.text;
    return s;
}

String Storage::checkTexts(JsonObjectConst doc, const AppConfig& cur) {
    return joinTexts(configTextProblems(doc, &cur, TextMode::Change));
}

// The notes from the clock's own files (OnClock): written by the loads (main
// task at start-up), read and cleared by web handlers (core 0) - so under a lock.
static std::mutex s_notesLock;
static std::vector<Storage::TextNote> s_notes;
static bool writeJsonAtomic(const char* path, const JsonDocument& doc);   // below

// The notes are kept in TEXT_NOTES_PATH too (2026-11-15): the next save writes the shortened
// text back, so after a restart the file no longer shows it was cut - found when renaming the
// clock started to restart it. A note now stays until that text is changed (clearTextNote),
// the settings or events are restored (forgetTextNotes) or the clock is reset (a clock data path).
// Said on the clock's screen too (the user, 2026-11-15: found without anyone doing anything, the
// clock says it - "Error - see Settings" on the status slide), for
// TEXT_NOTES_SCREEN_DAYS from the day it first showed it; a new problem starts them again.
// Settings lists them until each text is changed, and counts each new one; "OK, seen" there takes them off the
// screen (the user, 2026-11-15: each problem on its own - a new one is unseen again): Problems.h "texts". The
// file: {"day": <that local day, 0 = not shown yet>, "notes": [{key, text}...]} ("seen" too until 2026-12-06 - read
// once into Problems.h; a plain list until 2026-11-15: still read).
static const long TEXT_NOTES_SCREEN_DAYS = 3;   // === TUNABLE: days the screen says it
TUNABLE_SHARED(TEXT_NOTES_SCREEN_DAYS)
static long s_notesDay = 0;

struct NotesFile { long day = 0; bool seen = false; std::vector<Storage::TextNote> notes; };
static NotesFile readNotesFile();
static bool sameNotes(const std::vector<Storage::TextNote>& a, const std::vector<Storage::TextNote>& b) {
    if (a.size() != b.size()) return false;
    for (size_t i = 0; i < a.size(); i++) if (a[i].key != b[i].key || a[i].text != b[i].text) return false;
    return true;
}
static void writeNotesDoc(const std::vector<Storage::TextNote>& notes, long day) {
    JsonDocument doc;
    doc["day"] = day;
    JsonArray a = doc["notes"].to<JsonArray>();
    for (const auto& n : notes) { JsonObject o = a.add<JsonObject>(); o["key"] = n.key; o["text"] = n.text; }
    writeJsonAtomic(TEXT_NOTES_PATH, doc);
}
static void writeNotesFile(const std::vector<Storage::TextNote>& notes) {   // s_notesLock held
    if (notes.empty()) {
        s_notesDay = 0;
        if (LittleFS.exists(TEXT_NOTES_PATH)) FileTools::remove(TEXT_NOTES_PATH);
        // every text changed - only ever by someone at the page (a save, an import, a restore): seen by them
        Problems::forget(Problems::Kind::Texts);
        return;
    }
    NotesFile now = readNotesFile();
    // A note not there before: a new problem - the screen says it for its days again, unseen, and Settings counts it
    bool grew = false;
    for (const auto& n : notes) {
        bool had = false;
        for (const auto& o : now.notes) had |= o.key == n.key && o.text == n.text;
        if (!had) Problems::happened(Problems::Kind::Texts, n.text, true);
        grew |= !had;
    }
    // the first start of a version after 2026-12-06: the notes kept by an older one (its "seen" with them)
    if (!grew) Problems::carriedOver(Problems::Kind::Texts, notes.back().text, now.seen, true);
    long day = grew ? 0 : (s_notesDay ? s_notesDay : now.day);
    s_notesDay = day;
    if (sameNotes(now.notes, notes) && day == now.day && !now.seen) return;   // the same already: no write (every start loads them)
    writeNotesDoc(notes, day);
}

static NotesFile readNotesFile() {   // a small file of our own: read at start and on a change
    NotesFile out;
    File f = LittleFS.open(TEXT_NOTES_PATH, "r");
    if (!f) return out;
    JsonDocument doc;
    bool bad = deserializeJson(doc, f) != DeserializationError::Ok;
    f.close();
    if (bad) return out;   // damaged: the loads say again what they find
    JsonArrayConst list = doc.is<JsonArray>() ? doc.as<JsonArrayConst>() : doc["notes"].as<JsonArrayConst>();
    if (doc.is<JsonObject>()) { out.day = doc["day"] | 0L; out.seen = doc["seen"] | false; }
    for (JsonObjectConst o : list) {
        const char* k = o["key"] | "";
        const char* t = o["text"] | "";
        if (k[0] && t[0] && strlen(k) < TEXT_NOTE_KEY_LIMIT_BYTES && strlen(t) < TEXT_NOTE_TEXT_LIMIT_BYTES) out.notes.push_back({k, t});
    }
    return out;
}

bool Storage::textNotesOnScreen(long today) {   // the module's own rule; "seen" is Problems.h's
    // The main loop's question, each round: while a save holds the notes (writing their file - a flash
    // write) the last answer stands, the screen doesn't wait for it (2026-12-11, a code review).
    static std::atomic<bool> s_lastAnswer{false};
    std::unique_lock<std::mutex> g(s_notesLock, std::try_to_lock);
    if (!g.owns_lock()) return s_lastAnswer;
    bool on;
    if (s_notes.empty() || !Problems::unseen(Problems::Kind::Texts)) on = false;   // seen: its days don't start
    else if (today <= 0) on = true;   // the date not known yet: say it
    else {
        if (!s_notesDay) {   // first on the screen today: the days count from here (written once)
            NotesFile inFile = readNotesFile();
            s_notesDay = inFile.day ? inFile.day : today;
            if (!inFile.day) writeNotesDoc(s_notes, s_notesDay);
        }
        on = today - s_notesDay < TEXT_NOTES_SCREEN_DAYS;
    }
    s_lastAnswer = on;
    return on;
}

static void replaceNotes(bool events, std::vector<Storage::TextNote> fresh) {
    std::lock_guard<std::mutex> g(s_notesLock);
    auto kind = [events](const Storage::TextNote& n) { return n.key.startsWith("event:") == events; };
    s_notes.erase(std::remove_if(s_notes.begin(), s_notes.end(), kind), s_notes.end());
    // Kept from before (this kind, a key the load found nothing for now), then what it found
    const NotesFile before = readNotesFile();
    for (const auto& n : before.notes) {
        if (!kind(n)) continue;
        bool found = false;
        for (const auto& f : fresh) found |= f.key == n.key;
        if (!found) s_notes.push_back(n);
    }
    for (auto& n : fresh) s_notes.push_back(n);
    for (auto& n : fresh) DiagnosticLog::record("Storage", Texts::logTextTooLongInFile, n.text.c_str());
    // Both kinds in the file: the other kind's notes come from it as they were
    std::vector<Storage::TextNote> all = s_notes;
    for (const auto& n : before.notes) {
        if (kind(n)) continue;
        bool have = false;
        for (const auto& a : all) have |= a.key == n.key && a.text == n.text;
        if (!have) all.push_back(n);
    }
    writeNotesFile(all);
}
std::vector<Storage::TextNote> Storage::textNotes() {
    std::lock_guard<std::mutex> g(s_notesLock);
    return s_notes;
}
void Storage::clearTextNote(const String& key) {
    std::lock_guard<std::mutex> g(s_notesLock);
    size_t before = s_notes.size();
    s_notes.erase(std::remove_if(s_notes.begin(), s_notes.end(), [&](const TextNote& n) { return n.key == key; }), s_notes.end());
    if (s_notes.size() != before) writeNotesFile(s_notes);
}
void Storage::clearTextNotes(const String& prefix) {
    std::lock_guard<std::mutex> g(s_notesLock);
    size_t before = s_notes.size();
    s_notes.erase(std::remove_if(s_notes.begin(), s_notes.end(), [&](const TextNote& n) { return n.key.startsWith(prefix); }), s_notes.end());
    if (s_notes.size() != before) writeNotesFile(s_notes);
}
void Storage::forgetTextNotes(bool config, bool events) {
    std::lock_guard<std::mutex> g(s_notesLock);
    s_notes.erase(std::remove_if(s_notes.begin(), s_notes.end(), [&](const TextNote& n) {
        return n.key.startsWith("event:") ? events : config; }), s_notes.end());
    writeNotesFile(s_notes);
}

// Replaces `path` only with content that is known to be complete: written to
// "<path>.tmp", its size on flash checked against what was serialized, then
// renamed over the real file (LittleFS rename replaces the target atomically). Until that rename
// the previous file is untouched, so whatever goes wrong mid-save - a reset,
// a power cut, or a serialize that produced nothing - the clock keeps its
// last good settings/events. On 2026-10-16 config.json was found EMPTY after
// a restart (every setting reverted to defaults); the exact mechanism wasn't
// pinned down, so failures here are also logged to make a repeat traceable.
static bool writeJsonAtomic(const char* path, const JsonDocument& doc) {
    return FileTools::writeJsonAtomic(path, doc);   // whole or not at all - see FileTools.h
}

// =============================================================================
// saveConfig()
// =============================================================================

// Uptime::ms() of the oldest change waiting for saveConfigSoon()'s save, 0 = none.
static std::atomic<int64_t> s_saveSoonSinceMs{0};

void Storage::saveConfigSoon() {
    int64_t none = 0;
    s_saveSoonSinceMs.compare_exchange_strong(none, Uptime::ms() | 1);
}

// A settings save that failed (2026-12-02): tried again by loop(), its reason for Settings.
// Written by any task that saves -> one lock.
static std::mutex          s_cfgProblemLock;
static String              s_cfgProblem;          // "" = the last save worked (Settings: Problems.h "save")
static uint64_t            s_cfgFailures = 0;     // in a row
static int64_t             s_cfgFailingSinceMs = 0;   // Uptime::ms() of the first of them
static std::atomic<int64_t> s_cfgRetryAtMs{0};    // Uptime::ms() of the next try, 0 = none due
static int64_t             s_cfgRetryWaitMs = 0;

// A save still failing when the clock restarts loses its changes (memory only) - and, until 2026-12-06, the
// warning too: after the restart nothing said a thing. So while one fails, a note waits in the chip's NVS
// (ClockNvs - written only when the failing starts or its reason changes, removed when a save works); the next
// start finds it, keeps it as "lost" and Settings says so ("Error - see Settings") until "OK, seen" (the user,
// 2026-12-06). A factory reset removes both: its settings replace whatever was lost.
static const char* const CFG_FAILING_NVS_KEY = "cfgFailing";   // "<when>\n<why>" while a save keeps failing
static const char* const CFG_LOST_NVS_KEY    = "cfgLost";      // the same, found at a start: lost, until "OK, seen"
static String              s_cfgFailingSince;     // local time text of the first failure (its NVS note says it)

static void cfgSaved(bool ok, const String& why) {
    enum { NVS_NONE, NVS_NOTE, NVS_CLEAR } nvs = NVS_NONE;
    String note;
    {
        std::lock_guard<std::mutex> g(s_cfgProblemLock);
        if (ok) {
            if (s_cfgFailures) {
                DiagnosticLog::record("Storage", Texts::logOperationWorksAgainAfterFailedAttempts, Texts::logSettingsSaveStreakName,
                                      (unsigned long long)s_cfgFailures, DiagnosticLog::duration(Uptime::ms() - s_cfgFailingSinceMs).c_str());
                nvs = NVS_CLEAR;
            }
            s_cfgProblem = ""; s_cfgFailures = 0; s_cfgRetryWaitMs = 0; s_cfgRetryAtMs = 0;
        } else {
            if (!s_cfgFailures || why != s_cfgProblem) nvs = NVS_NOTE;   // it starts failing, or for another reason
            s_cfgProblem = why;
            if (!s_cfgFailures) { s_cfgFailingSinceMs = Uptime::ms(); s_cfgFailingSince = NTPManager::localNowText(); }
            s_cfgFailures++;
            s_cfgRetryWaitMs = s_cfgRetryWaitMs ? std::min<int64_t>(s_cfgRetryWaitMs * 2, CFG_RETRY_MAX_MS) : CFG_RETRY_FIRST_MS;
            s_cfgRetryAtMs = Uptime::ms() + s_cfgRetryWaitMs;
            note = s_cfgFailingSince + "\n" + why;
        }
    }
    // the chip's NVS after the lock (Settings' status waits on it): its own flash area, a short write
    if (nvs == NVS_NOTE) ClockNvs::putString(CFG_FAILING_NVS_KEY, note);
    else if (nvs == NVS_CLEAR) ClockNvs::remove(CFG_FAILING_NVS_KEY);
    // Settings (Problems.h "save"): failing = there (another reason = another occurrence); saved = put right
    if (!ok) Problems::present(Problems::Kind::Save, Texts::fill(Texts::answerSettingsSaveProblemKeepsTrying, why));
    else if (nvs == NVS_CLEAR) Problems::gone(Problems::Kind::Save);
}

static String lostText(const String& note) {   // "<when>\n<why>" -> Settings' words
    int nl = note.indexOf('\n');
    String when = nl > 0 ? note.substring(0, nl) : String(Texts::answerTimeNotKnownThen);
    return Texts::fill(Texts::answerSettingsLostAtRestart, when, note.substring(nl + 1));
}

// At the start (loadConfig()): a save that was still failing when the clock went down = its changes are lost.
// Settings says it (Problems.h "lost") until "OK, seen", which ends it; the NVS note stays until then too - a start
// before the problems were written says it from the note again (carriedOver: never twice).
static void takeSettingsLostNote() {
    // No save is failing at a start: one that still failed at the restart is said as changes lost now (below), not
    // as "put right" - its record goes
    Problems::forget(Problems::Kind::Save);
    String failing = ClockNvs::getString(CFG_FAILING_NVS_KEY);
    if (failing.length()) {
        // the "failing" note goes only once the "lost" one holds it - else both were gone (2026-12-11, a code review)
        if (ClockNvs::putString(CFG_LOST_NVS_KEY, failing)) ClockNvs::remove(CFG_FAILING_NVS_KEY);
        int nl = failing.indexOf('\n');
        DiagnosticLog::record("Storage", Texts::logSettingsLostAtRestart, failing.substring(0, nl < 0 ? 0 : nl).c_str(), failing.substring(nl + 1).c_str());
        Problems::happened(Problems::Kind::Lost, lostText(failing), false);
        return;
    }
    String lost = ClockNvs::getString(CFG_LOST_NVS_KEY);
    if (lost.length()) Problems::carriedOver(Problems::Kind::Lost, lostText(lost), false, false);
}
void Storage::lostNoteSeen() { ClockNvs::remove(CFG_LOST_NVS_KEY); }
static void forgetSettingsNotes() {
    ClockNvs::remove(CFG_LOST_NVS_KEY);
    ClockNvs::remove(CFG_FAILING_NVS_KEY);
}
// "/unreadable/events-2.json" -> "events.json": the file it was
static String asideOriginal(const String& aside) {
    String name = aside.substring(aside.lastIndexOf('/') + 1);
    int dot = name.lastIndexOf('.'), dash = name.lastIndexOf('-', dot);
    if (dot > 0 && dash > 0 && dash < dot) {
        bool digits = true;
        for (int i = dash + 1; i < dot; i++) if (!StringTools::asciiDigit(name[i])) digits = false;
        if (digits) name = name.substring(0, dash) + name.substring(dot);
    }
    return name;
}

// Files set aside as unreadable: each one is an occurrence of Problems.h "unreadable" (FileTools::setAside()).
// Before 2026-12-06 they were one problem, "seen" kept in FS_UNREADABLE_SEEN_PATH: at the first start of a version
// after that, carried over once (the newest file as its reason), then that file goes.
static void carryOverUnreadable() {
    std::vector<String> files = FileTools::setAsideFiles();
    if (files.empty()) Problems::gone(Problems::Kind::Unreadable);   // removed by hand (repaired): put right
    if (!files.empty() && !Problems::listed(Problems::Kind::Unreadable)) {
        std::vector<String> seenFiles;
        File f = LittleFS.open(FS_UNREADABLE_SEEN_PATH, "r");
        while (f && f.available()) {
            String line = f.readStringUntil('\n');
            line.trim();
            if (line.length()) seenFiles.push_back(line);
        }
        if (f) f.close();
        bool seen = true;
        for (const String& p : files) if (std::find(seenFiles.begin(), seenFiles.end(), p) == seenFiles.end()) seen = false;
        Problems::carriedOver(Problems::Kind::Unreadable, Texts::fill(Texts::answerFileUnreadableAtStartKeptAside, asideOriginal(files.back()), files.back()), seen, true);
    }
    if (LittleFS.exists(FS_UNREADABLE_SEEN_PATH)) FileTools::remove(FS_UNREADABLE_SEEN_PATH);
}
bool Storage::eventsSetAside() {
    for (const String& f : FileTools::setAsideFiles()) {
        String o = asideOriginal(f);
        if (String("/" + o).equalsIgnoreCase(FS_EVENTS_PATH) || String("/" + o).equalsIgnoreCase(FS_DELETED_EVENTS_PATH)) return true;
    }
    return false;
}

bool Storage::writeIsWaiting() { return s_saveSoonSinceMs || s_cfgRetryAtMs; }

void Storage::loop(const AppConfig& cfg) {
    int64_t since = s_saveSoonSinceMs;
    if (since && DisplayManager::goodMomentToWrite(since)) { saveConfig(cfg); return; }
    int64_t retryAt = s_cfgRetryAtMs;
    if (retryAt && Uptime::ms() >= retryAt && DisplayManager::goodMomentToWrite(retryAt)) saveConfig(cfg);
}

// One settings save at a time, from its check to its file in place (2026-12-06) - and none after a factory
// reset or a restore wrote theirs (s_cfgClosed, until the restart that follows them): a save waiting then
// wrote the old settings back over theirs, and the clock came back as before. The same rule as the events'
// (EventsLock::closeForReset). Order: this turn, then the settings lock (the copy) - never a save with the lock held.
static std::mutex s_cfgTurn;
static bool       s_cfgClosed = false;   // under s_cfgTurn

String Storage::changeAndSave(AppConfig& cfg, const std::function<void(AppConfig&)>& change) {
    std::unique_ptr<AppConfig> before(new AppConfig), after(new AppConfig);
    {
        SettingsLock::Guard g;
        *before = cfg;
        change(cfg);
        *after = cfg;
    }
    String why;
    if (saveConfig(cfg, &why, false)) return "";
    // Put back only what this change made, and only where nothing changed it since: the whole settings
    // put back also undid a slider moved, a network joined, room light learned meanwhile (2026-12-11, a
    // code review). Plain fields only, so byte by byte.
    static_assert(std::is_trivially_copyable<AppConfig>::value, "AppConfig is compared byte by byte here");
    {
        SettingsLock::Guard g;
        uint8_t* now = reinterpret_cast<uint8_t*>(&cfg);
        const uint8_t* was = reinterpret_cast<const uint8_t*>(before.get());
        const uint8_t* made = reinterpret_cast<const uint8_t*>(after.get());
        for (size_t i = 0; i < sizeof(AppConfig); i++)
            if (made[i] != was[i] && now[i] == made[i]) now[i] = was[i];
    }
    return Texts::fill(Texts::answerNotSavedBecause, why);
}

// Before waiting for the save turn: the order rule broken (the settings lock held) could hang both tasks.
static void checkSaveOrder() {
    if (SettingsLock::heldHere()) {
        DiagnosticLog::record("Storage", Texts::logBugSettingsSavedWithSettingsLockHeld);
#ifdef JC_FULL_SIM
        abort();   // the simulator's crash report names the place
#endif
    }
}

bool Storage::saveConfig(const AppConfig& live, String* why, bool keepTrying) {
    checkSaveOrder();
    std::lock_guard<std::mutex> turn(s_cfgTurn);
    if (s_cfgClosed) {
        DiagnosticLog::recordOnce("cfg-closed", "Storage", "%s", Texts::logSettingsSaveSkippedClockRestarting);
        if (why) *why = Texts::answerClockRestartingWithoutThisChange;   // the reason: callers say "Not saved: ..."
        return false;
    }
    return saveConfigInTurn(live, why, keepTrying);
}

// The turn first, then the flags (2026-12-16, the same race as WebUI's flushConfigSave(): a save under way has already
// taken s_saveSoonSinceMs - read first, "nothing waiting" returned while that save was still writing, and a backup read
// the old file). Waiting for the turn waits for that save: returned = config.json is current.
void Storage::writeWaiting(const AppConfig& cfg) {
    checkSaveOrder();
    std::lock_guard<std::mutex> turn(s_cfgTurn);
    if (s_cfgClosed) return;   // a factory reset's or restore's settings are the last ones
    if (s_saveSoonSinceMs || s_cfgRetryAtMs) saveConfigInTurn(cfg, nullptr, true);
}

// A factory reset's or a restore's settings: written, and every save after them refused until the restart.
static bool writeClosingSettings(const std::function<bool()>& write) {
    checkSaveOrder();
    std::lock_guard<std::mutex> turn(s_cfgTurn);
    if (!write()) return false;
    s_cfgClosed = true;
    return true;
}

// The settings file's content, key by key. One place: the save writes it, and a restore asks what kind of value each
// key holds (configKindProblems()) - a second list of the keys would drift (2026-12-20).
static void configToDoc(const AppConfig& cfg, JsonDocument& doc) {
    // Saved under "wifiPassword" (2, 3), but always in its encrypted form - the
    // plaintext only ever exists in RAM (see Storage.h, WI-FI PASSWORD SECURITY).
    for (int i = 0; i < WIFI_NETWORKS; i++) {
        doc[wifiConfigKey("wifiSSID", i)]     = wifiSsidAt(cfg, i);
        doc[wifiConfigKey("wifiPassword", i)] = Storage::encryptPassword(wifiPasswordAt(cfg, i));
    }
    doc["wifiLastNetwork"] = cfg.wifiLastNetwork;

    doc["projectName"] = cfg.projectName;

    doc["country"]  = cfg.locationCountry;
    doc["city"]     = cfg.locationCity;
    doc["lat"]      = cfg.latitude;
    doc["lon"]      = cfg.longitude;
    doc["tzid"]     = cfg.tzid;
    doc["tzPOSIX"]  = cfg.tzPOSIX;
    doc["rolloverMode"] = static_cast<int>(cfg.rolloverMode);
    doc["inIsrael"] = cfg.inIsrael;
    JsonArray placesArr = doc["places"].to<JsonArray>();
    for (int i = 0; i < WIFI_NETWORKS; i++) {
        const Place& p = cfg.places[i];
        JsonObject o = placesArr.add<JsonObject>();
        o["set"] = p.set; o["confirmed"] = p.confirmed;
        o["city"] = p.city; o["country"] = p.country; o["countryCode"] = p.countryCode;
        o["lat"] = p.lat; o["lon"] = p.lon;
        o["tzid"] = p.tzid; o["tzPOSIX"] = p.tzPOSIX; o["offsetSec"] = p.offsetSec;
    }
    doc["use24Hour"]= cfg.use24Hour;
    doc["autoUpdate"] = cfg.autoUpdate;
    if (cfg.updateFeed[0]) doc["updateFeed"] = cfg.updateFeed;
    doc["updateKey"] = cfg.updateKey;
    doc["updateKeyBy"] = cfg.updateKeyBy;
    if (cfg.mailTo[0]) doc["mailTo"] = cfg.mailTo;
    if (cfg.mailKey[0]) doc["mailKey"] = cfg.mailKey;
    if (cfg.mailPending[0]) doc["mailPending"] = cfg.mailPending;
    if (cfg.mailService[0]) doc["mailService"] = cfg.mailService;
    if (cfg.mailAskCode) doc["mailAskCode"] = true;

    JsonArray ntpArr = doc["ntpServers"].to<JsonArray>();
    for (int i = 0; i < NTP_SERVER_SLOTS; i++)   // all of them, empty ones too (see load)
        ntpArr.add(cfg.ntpServers[i]);

    doc["language"] = cfg.language;

    doc["debugTimeOffset"] = cfg.debugTimeOffset;
    doc["rotationMode"]    = static_cast<int>(cfg.rotationMode);
    doc["messageDwellSec"] = cfg.messageDwellSec;
    doc["separator"]       = cfg.messageSeparator;
    doc["scrollSpeed"]     = cfg.scrollSpeed;
    doc["fontCharGapPx"]   = cfg.fontCharGapPx;
    doc["fontWordGapPx"]   = cfg.fontWordGapPx;
    doc["fontWidthScalePct"] = cfg.fontWidthScalePct;

    doc["brightPct"]        = cfg.brightPct;
    doc["useLightSensor"]   = cfg.useLightSensor;
    doc["nightPct"]         = cfg.nightPct;
    doc["dayPct"]           = cfg.dayPct;
    doc["roomDarkPct"]      = roundf(cfg.roomDarkPct * 10) / 10;
    doc["roomLightPct"]     = roundf(cfg.roomLightPct * 10) / 10;
    doc["learnRoomLight"]   = cfg.learnRoomLight;

    doc["showHebrewYear"]    = cfg.showHebrewYear;
    doc["showShabbatShalom"] = cfg.showShabbatShalom;
    doc["calibX"] = cfg.calibX;
    doc["calibY"] = cfg.calibY;
    doc["calibW"] = cfg.calibW;
    doc["calibH"] = cfg.calibH;
    doc["calibTearUs"] = cfg.calibTearUs;

    doc["showRoshChodesh"]    = cfg.showRoshChodesh;
    doc["showFasts"]          = cfg.showFasts;
    doc["omerMode"]           = static_cast<int>(cfg.omerMode);
    doc["showSpecialShabbat"] = cfg.showSpecialShabbat;
    doc["showLiturgical"]     = cfg.showLiturgical;
    doc["showSwitchover"]     = cfg.showSwitchoverPhrases;
    doc["prayerSwitchDays"]   = cfg.switchoverWindowDays;
    doc["nusach"]             = static_cast<int>(cfg.nusach);
    doc["eventDayChange"]     = static_cast<int>(cfg.eventDayChange);
    doc["adarYahrzeit"]       = static_cast<int>(cfg.adarYahrzeit);
    Storage::writeShowWindows(doc.as<JsonObject>(), cfg);

    JsonArray orderArr = doc["contentOrder"].to<JsonArray>();
    for (int i = 0; i < (int)ContentType::COUNT; i++) orderArr.add(CONTENT_TYPE_KEYS[cfg.contentOrder[i]]);
    JsonObject freqObj = doc["contentFrequency"].to<JsonObject>();
    for (int t = 0; t < (int)ContentType::COUNT; t++) freqObj[CONTENT_TYPE_KEYS[t]] = cfg.contentFrequency[t];

    doc["pageLock"] = cfg.pageLock == PAGE_LOCK_AP ? "ap" : cfg.pageLock == PAGE_LOCK_OWN ? "own" : "off";
    if (cfg.pagePwHash[0]) { doc["pagePwHash"] = cfg.pagePwHash; doc["pagePwSalt"] = cfg.pagePwSalt; }
    doc["screenCode"] = cfg.screenCode;
    doc["setupComplete"] = cfg.setupComplete;

    doc["logLevel"] = cfg.logLevel;
    doc["logLevelUntil"] = cfg.logLevelUntil;
    if (cfg.apPassword[0]) doc["apPassword"] = cfg.apPassword;
}

static bool saveConfigInTurn(const AppConfig& live, String* why, bool keepTrying) {
    WritesUnderWay::Writing writing;   // the waiting marks are cleared here, before the file is written
    int64_t soon = s_saveSoonSinceMs.exchange(0);   // this save covers a waiting one
    int64_t retry = s_cfgRetryAtMs.exchange(0);     // and a retry (set again if this one fails too)
    // From one copy, taken under the lock (SettingsLock.h): the file is measured and written from the same,
    // unchanging settings - one whole state, never half of a change the web task makes meanwhile.
    std::unique_ptr<AppConfig> copy = SettingsLock::copy(live);
    JsonDocument doc;
    configToDoc(*copy, doc);

    String failed;
    bool ok = FileTools::writeJsonAtomic(FS_CONFIG_PATH, doc, &failed);
    if (ok || keepTrying) cfgSaved(ok, failed);   // a failure: tried again by loop(), said in Settings
    else {   // the caller puts its change back; whatever was waiting before still is
        if (soon) { int64_t none = 0; s_saveSoonSinceMs.compare_exchange_strong(none, soon); }
        if (retry) { int64_t none = 0; s_cfgRetryAtMs.compare_exchange_strong(none, retry); }
    }
    if (!ok) { if (why) *why = failed; return false; }
    CLOCK_LOGF("Storage", Texts::logSettingsSaved);
    return true;
}

// =============================================================================
// loadEvents() / saveEvents()
// =============================================================================

// See PersonalEvent::id's comment (Config.h) for why a 64-bit hardware-RNG
// value rather than a persisted counter: a counter's uniqueness guarantee
// only holds as long as its own saved state is never lost or rolled back,
// and this project has already shown real ways that happens (stale config
// restores, uploadfs). A random id needs no memory of what came before, so
// none of those scenarios can produce a collision - the existence check
// below is just a (practically never-taken) belt-and-suspenders loop, not
// what actually makes this safe.
String Storage::generateEventId(const EventList& existing) {
    while (true) {
        uint64_t candidate = ((uint64_t)esp_random() << 32) | esp_random();
        char buf[17];
        snprintf(buf, sizeof(buf), "%016llx", (unsigned long long)candidate);
        bool collision = false;
        for (const auto& ev : existing) {
            if (strcmp(ev.id, buf) == 0) { collision = true; break; }
        }
        if (!collision) return String(buf);
    }
}

// Used by loadEvents(). There's exactly one real
// events.json for this device, already on the current schema (id, jM as an
// int, jYNum as an int) - no older schema can ever reappear, so this reads
// it directly with no backward-compatibility branching.
// ─── Events <-> JSON: the one mapping (2026-11-14) ───────────────────────────
// Was written four times (load, save, the page's list, the page's save/import);
// only the page's way checked the type, the icon and the picture ids - a file
// edited by hand could name any path as a picture.
static const Storage::EventType EVENT_TYPES[] = {
    { "birthday", "🎂" }, { "wedding", "💍" }, { "yahrzeit", "🕯️" }, { "other", "🗓️" },
};
const Storage::EventType* Storage::eventTypes(size_t& count) {
    count = sizeof(EVENT_TYPES) / sizeof(EVENT_TYPES[0]);
    return EVENT_TYPES;
}
String Storage::normalizeEventType(const String& raw) {
    String t = raw;
    t.trim();
    t.toLowerCase();
    for (const auto& et : EVENT_TYPES) if (t == et.type) return t;
    return "";
}
const char* Storage::defaultIconForType(const char* type) {
    for (const auto& et : EVENT_TYPES) if (!strcmp(type, et.type)) return et.icon;
    return EVENT_TYPES[sizeof(EVENT_TYPES) / sizeof(EVENT_TYPES[0]) - 1].icon;   // unknown: "other"'s
}

// An event's date numbers as given - both shapes: the file's "jM" (1 = Tishrei
// ... 13 = Adar II), or the page's month name plus isAdarII. Shared by
// eventProblems() (what to say) and eventFromJson() (what to keep).
Storage::EventDate Storage::eventDateOf(JsonObjectConst in) {
    EventDate d;
    d.gD = in["gD"] | 0; d.gM = in["gM"] | 0; d.gY = in["gY"] | 0;
    d.jD = in["jD"] | 0;
    if (in["jM"].is<int>()) d.jM = in["jM"].as<int>();
    else if (in["jMonth"].is<const char*>()) {
        int m = JewishDateEngine::getMonthFromName(in["jMonth"] | "");
        d.jM = (m == HebrewMonths::ADAR && (in["isAdarII"] | false)) ? HebrewMonths::ADAR_II : m;
    }
    d.jY = in["jYNum"].is<int>() ? in["jYNum"].as<int>() : (in["jY"] | 0);
    // Adar I by name (both shapes; written only when true - files without it read as before, 2026-12-12)
    d.adarA = d.jM == HebrewMonths::ADAR && (in["isAdarI"] | false);
    return d;
}

void Storage::eventFromJson(JsonObjectConst in, PersonalEvent& e, EventJson shape) {
    e = PersonalEvent{};
    StringTools::utf8Copy(e.id, in["id"] | "");
    StringTools::utf8Copy(e.name, in["name"] | "");   // too long: eventProblems() first
    // Only real dates are kept (DateRules; eventProblems() said what's wrong
    // first): a year outside LIMITS -> no year; a date no year has, or not in
    // its year -> no date (the event then incomplete - the page flags it)
    // instead of feeding date arithmetic nonsense. Only from a file edited by
    // hand, or a client other than the page - those are refused before this.
    EventDate d = eventDateOf(in);
    (void)shape;   // both shapes read by eventDateOf()
    if (!inRange(EVENT_GREG_YEAR_RANGE, d.gY)) d.gY = 0;
    if (!inRange(EVENT_HEB_YEAR_RANGE, d.jY))  d.jY = 0;
    if (!DateRules::validGregorian(d.gY, d.gM, d.gD)) { d.gD = 0; if (d.gM < 0 || d.gM > 12) d.gM = 0; }
    if (!DateRules::validHebrew(d.jY, d.jM, d.jD))    { d.jD = 0; if (d.jM < 0 || d.jM > 13) d.jM = 0; }
    if (DateRules::adarAProblem(d.jY, d.jM, d.adarA)) d.jD = 0;   // Adar I in a common year: no date, like Adar II there
    e.jAdarA = d.adarA && d.jM == HebrewMonths::ADAR && d.jY == 0;   // with a year, the year says which Adar
    e.hasGregorian = in["hasG"] | false;
    e.gDay   = d.gD; e.gMonth = d.gM; e.gYear = d.gY;
    e.afterSunset  = in["afterSunset"] | false;
    e.hasJewish    = in["hasJ"] | false;
    e.jDay   = d.jD; e.jMonth = d.jM; e.jYear = d.jY;
    StringTools::utf8Copy(e.type, normalizeEventType(in["type"] | "birthday").c_str());
    StringTools::utf8Copy(e.icon, in["icon"] | "");
    if (!e.icon[0]) StringTools::utf8Copy(e.icon, defaultIconForType(e.type));
    const char* image = in["image"] | "";          // a picture from the library, or none
    if (ImageLibrary::isValidId(image)) StringTools::utf8Copy(e.image, image);
    const char* iconImage = in["iconImage"] | "";  // the icon as a picture, or none
    if (ImageLibrary::isValidId(iconImage)) StringTools::utf8Copy(e.iconImage, iconImage);
    e.warningDays = clampTo(EVENT_WARN_DAYS_RANGE, in["warn"] | 0);   // Config.h LIMITS
}

void Storage::eventToJson(const PersonalEvent& e, JsonObject out, EventJson shape) {
    out["id"]          = e.id;
    out["name"]        = e.name;
    out["hasG"]        = e.hasGregorian;
    out["gD"]          = e.gDay;
    out["gM"]          = e.gMonth;
    out["gY"]          = e.gYear;
    out["afterSunset"] = e.afterSunset;
    out["hasJ"]        = e.hasJewish;
    out["jD"]          = e.jDay;
    if (shape == EventJson::File) {
        out["jM"] = e.jMonth;
    } else {
        out["jMonth"]   = (e.jMonth == 13) ? "אדר" : JewishDateEngine::getMonthName(e.jMonth);
        out["isAdarII"] = (e.jMonth == 13);
    }
    if (e.jAdarA) out["isAdarI"] = true;   // only when it is: older files stay as they were
    out["jYNum"] = e.jYear;
    char yHeb[32] = "";   // the year as written, for people reading the file - none without a year
    // (2026-11-18: numToGematria(0) says "?" since 2026-11-13 - every yearless Hebrew event read
    // "17 אדר ?" in Settings' search and in events.json)
    if (e.jYear >= MINIMUM_HEBREW_YEAR_FOR_GEMATRIA)  JewishDateEngine::yearToGematria(e.jYear, yHeb, sizeof(yHeb));
    else if (e.jYear > 0) JewishDateEngine::numToGematria(e.jYear, yHeb, sizeof(yHeb));
    out["jY"]    = yHeb;
    out["icon"]  = e.icon;
    out["warn"]  = e.warningDays;
    out["type"]  = e.type[0] ? e.type : "birthday";
    out["image"] = e.image;                             // ImageLibrary id, "" = none
    if (e.iconImage[0]) out["iconImage"] = e.iconImage;   // only when there is one: older files stay as they were
}

// onClock: the clock's own events.json - texts too long are noted for the page.
static void parseEventsFromDoc(JsonDocument& doc, EventList& events, bool onClock) {
    JsonArray arr = doc.as<JsonArray>();
    int count = min((int)arr.size(), MAX_EVENTS);
    events.clear();
    if (onClock) {
        std::vector<Storage::TextNote> notes;
        for (int i = 0; i < count; i++) Storage::eventProblems(arr[i].as<JsonObjectConst>(), i + 1, Storage::TextMode::OnClock, notes);
        // More than it holds (edited by hand, another version): kept as far as it goes, said in
        // Settings like a text cut short - never dropped silently (2026-11-20)
        if ((int)arr.size() > MAX_EVENTS)
            notes.push_back({"event:count", Texts::fill(Texts::answerEventsFileTooManyKeptFirst, String((int)arr.size()), String(MAX_EVENTS), String(MAX_EVENTS))});
        replaceNotes(true, notes);
    }
    // PsramAllocator (PsramVector.h) throws std::bad_alloc if PSRAM is too
    // full/fragmented to grow the vector - unlike the Web UI's upsert/import
    // handlers, there is no percentage-free pre-check at either of this
    // function's two call sites (boot-time loadEvents(), and /api/restore's
    // the restore before 2026-11-18), so this is the only guard they get. On failure,
    // keep whatever was already parsed rather than losing the whole list.
    try {
        events.reserve(count);
        for (int i = 0; i < count; i++) {
            PersonalEvent e;
            Storage::eventFromJson(arr[i].as<JsonObjectConst>(), e, Storage::EventJson::File);
            events.push_back(e);
        }
    } catch (const std::bad_alloc&) {
        DiagnosticLog::record("Storage", Texts::logOutOfMemoryLoadingEventsKeptSome, (int)events.size(), count);
    }
}

bool Storage::loadEvents(EventList& events, const char* path) {
    events.clear();
    if (!exists(path)) return true;

    File f = LittleFS.open(path, "r");
    if (!f) {   // moved aside: the next save would write over it with what the clock has (nothing)
        FileTools::setAside(path, Texts::answerItCouldNotBeOpened);
        return false;
    }

    FileTools::skipUtf8ByteOrderMark(f);

    JsonDocument doc;
    DeserializationError err = deserializeJson(doc, f);
    f.close();
    if (err) {
        FileTools::setAside(path, err.c_str());
        return false;
    }
    if (!doc.is<JsonArray>()) {   // readable but not a list of events: as loadConfig()
        FileTools::setAside(path, Texts::answerItIsNotTheRightKindOfFile);
        return false;
    }

    parseEventsFromDoc(doc, events, strcmp(path, FS_EVENTS_PATH) == 0);
    CLOCK_LOGF("Storage", Texts::logPersonalEventsLoadedFromFile, (int)events.size(), path);
    return true;
}

bool Storage::saveEvents(const EventList& events, const char* path, String* why) {
    JsonDocument doc;
    JsonArray arr = doc.to<JsonArray>();

    for (const auto& e : events) eventToJson(e, arr.add<JsonObject>(), EventJson::File);

    if (!FileTools::writeJsonAtomic(path, doc, why)) return false;
    CLOCK_LOGF("Storage", Texts::logPersonalEventsSavedToFile, (int)events.size(), path);
    return true;
}

// =============================================================================
// Bundled backup / restore
// =============================================================================
//
// Backup format:
//   { "version": "1.1.0", "config": { ... }, "events": [ ... ] }
//
// The backup's "config" is config.json as stored, so the Wi-Fi password is in
// it in encrypted form (key "wifiPassword") - restoring a backup in AP mode
// immediately restores the Wi-Fi credentials.

bool Storage::exportBackup(String& out, String& why) {
    // Build without re-parsing the files, to avoid large intermediate documents. Every step checked
    // (2026-12-11, a code review): a file not read whole, or no room to put them together = no backup.
    out = String();
    String cfg = "{}", evts = "[]";
    if (exists(FS_CONFIG_PATH) && !FileTools::readWhole(FS_CONFIG_PATH, cfg, &why)) return false;
    if (exists(FS_EVENTS_PATH) && !FileTools::readWhole(FS_EVENTS_PATH, evts, &why)) return false;
    size_t want = cfg.length() + evts.length() + BACKUP_EXTRA_RESERVE_BYTES;
    if (!out.reserve(want)) { why = Texts::fill(Texts::answerReadNoMemoryForWholeFile, "backup", String((unsigned)want)); return false; }
    out  = "{\"version\":\"";
    out += FIRMWARE_VERSION;
    out += "\",\"config\":";
    out += cfg;
    out += ",\"events\":";
    out += evts;
    out += "}";
    return true;
}

// What kind of value a settings key holds: the clock's own file says it (configToDoc() of the defaults). A restored
// file with another kind in a key (a word where a number goes) was taken with that setting's default and not a
// word said (2026-12-20): refused instead, the key named. Only plain values are compared - a list or a group
// has older forms a restore still takes (the time servers' single name).
namespace {
enum class ValueKind : uint8_t { Number, TrueOrFalse, Text, List, Group, Nothing };
ValueKind kindOf(JsonVariantConst v) {
    if (v.is<bool>()) return ValueKind::TrueOrFalse;
    if (v.is<const char*>()) return ValueKind::Text;
    if (v.is<JsonArrayConst>()) return ValueKind::List;
    if (v.is<JsonObjectConst>()) return ValueKind::Group;
    if (v.isNull()) return ValueKind::Nothing;
    return ValueKind::Number;
}
const char* kindWords(ValueKind k) {
    switch (k) {
        case ValueKind::Number:      return Texts::answerValueKindNumber;
        case ValueKind::TrueOrFalse: return Texts::answerValueKindTrueOrFalse;
        case ValueKind::Text:        return Texts::answerValueKindText;
        case ValueKind::List:        return Texts::answerValueKindList;
        case ValueKind::Group:       return Texts::answerValueKindGroup;
        default:                     return Texts::answerValueKindNothing;
    }
}
}  // namespace

String Storage::configKindProblems(JsonObjectConst config) {
    if (config.isNull()) return "";
    std::unique_ptr<AppConfig> defaults(new AppConfig());
    applyDefaults(*defaults);
    JsonDocument reference;
    configToDoc(*defaults, reference);
    String out;
    for (JsonPairConst kv : config) {
        JsonVariantConst want = reference[kv.key().c_str()];
        if (want.isNull()) continue;   // not a setting this clock knows (or one it leaves out while empty)
        ValueKind w = kindOf(want), got = kindOf(kv.value());
        if (w == got || w == ValueKind::List || w == ValueKind::Group) continue;
        out += (out.length() ? "\n" : "") + Texts::fill(Texts::answerSettingWrongKindOfValue, kv.key().c_str(), kindWords(w), kindWords(got));
    }
    return out;
}

bool Storage::importBackup(const String& json, String& why) {
    // We parse just enough to extract the two sub-sections
    JsonDocument doc;
    if (deserializeJson(doc, json)) {
        LOG_AT(LogLevel::WARN, "Storage", Texts::logRestoreBackupParseErrorUploadRejected);
        why = Texts::answerInvalidBackupFormat;
        return false;
    }
    // Made by a version this one can read? (VersionRule.h - the page passes an Excel file's on)
    why = VersionRule::dataProblem(FIRMWARE_VERSION, doc["version"] | "", Texts::answerThisBackupSubject);
    if (why.length()) {
        why = Texts::fill(Texts::answerRestoreRefused, why);
        LOG_AT(LogLevel::WARN, "Storage", Texts::logRestoreRefusedWithReason, why.c_str());
        return false;
    }
    // Settings only (the user, 2026-11-18): events come in through the Excel import alone - with
    // its row checks, Undo and pictures. This door replaced every event at once, used by nothing.
    if (!doc["events"].isNull()) {
        why = Texts::answerRestoreRefusedSettingsOnly;
        return false;
    }
    // Every text against its limit before anything is written: all or nothing.
    std::vector<TextNote> bad = configTextProblems(doc["config"].as<JsonObjectConst>(), nullptr, TextMode::Restore);
    if (!bad.empty()) {
        why = Texts::fill(Texts::answerRestoreRefusedTooLong, joinTexts(bad));
        return false;
    }
    // ... and every value of the kind its setting is (a word where a number goes was taken as the default, unsaid)
    String wrongKind = configKindProblems(doc["config"].as<JsonObjectConst>());
    if (wrongKind.length()) {
        why = Texts::fill(Texts::answerRestoreRefusedWrongKindOfValue, wrongKind);
        LOG_AT(LogLevel::WARN, "Storage", Texts::logRestoreRefusedWithReason, why.c_str());
        return false;
    }
    why = "";

    bool ok = true;
    // What is replaced takes its notes with it (nothing in a restore is too long: refused above)
    forgetTextNotes(!doc["config"].isNull(), false);

    if (doc["config"]) {
        String cfgStr, failed;
        serializeJson(doc["config"], cfgStr);
        if (!importConfigBackup(cfgStr, &failed)) { ok = false; why = Texts::fill(Texts::answerNotSavedBecause, failed); }   // its reason, never an empty answer
    }

    return ok;
}

// ─── Individual section backup ────────────────────────────────────────────────

bool Storage::importConfigBackup(const String& json, String* why) {
    JsonDocument doc;
    DeserializationError err = deserializeJson(doc, json);
    if (err) { if (why) *why = err.c_str(); return false; }
    // ... and no settings save after it until the restart that follows (it would write the old ones back)
    if (!writeClosingSettings([&] { return FileTools::writeJsonAtomic(FS_CONFIG_PATH, doc, why); })) return false;
    // The settings file is whole again: a save that was failing is over - its changes replaced by the restore, not
    // lost (2026-12-13, the proxy audit: only a save through saveConfigInTurn() ended it, so the restart after a
    // restore said "settings changes lost at the restart")
    cfgSaved(true, String());
    return true;
}

// =============================================================================
// Utility
// =============================================================================

bool Storage::exists(const char* path) { return LittleFS.exists(path); }
bool Storage::remove(const char* path) { return FileTools::remove(path); }
// One count (FileTools::freeBytes()): "used" above "total" is 0 free - a plain subtraction wrapped
// to a huge number, and every room check passed (found with the simulator, 2026-12-02).
size_t Storage::freeBytes() { return FileTools::freeBytes(); }
