#pragma once

#include <Arduino.h>
#include "Texts.h"
#include "PsramVector.h"

// =============================================================================
// Config.h
// JewishClock - hardware facts + defaults of persisted settings.
//
// WHAT GOES WHERE:
//   - Here: hardware facts (pins, panel size, bus speeds, I2C address,
//     backlight PWM) and the default value of every setting saved in
//     config.json. If you move a wire, change the number here. Nowhere else.
//   - Every other adjustable value (retry intervals, timeouts, thresholds)
//     lives at the top of the one .cpp that uses it, under a
//     `// === TUNABLES ===` banner, with its unit in its name (_MS, _SEC,
//     _DBM...). It moves to a header only once a second file needs it.
//
//   TO LIST EVERY TUNABLE IN THE PROJECT: search the code for "TUNABLES".
//
//   A value is described only where it's defined; anywhere else, point to it.
//   Pin numbers = GPIO numbers printed on the ESP32-S3 board.
// =============================================================================


// =============================================================================
// FIRMWARE VERSION
// =============================================================================

// FIRMWARE_VERSION: include/Version.h.

// =============================================================================
// CUSTOM GLYPHS
// =============================================================================

// =============================================================================
// ENUMERATIONS (Modes)
// =============================================================================

enum class RolloverMode : int {
    Sunset = 0,
    Tzeit = 1,
    Midnight = 2
};

enum class RotationMode : int {
    Alternating = 0,
    SingleScroll = 1
};

enum class OmerMode : int {
    Off = 0,          // only in old config.json files - loadConfig() turns it into the Omer row's "Off"
    ShortText = 1,
    FullText = 2,
    Abbreviated = 3,
    Compact = 4       // "23 = 3 שבועות + 2 ימים", shortened until it fits the window (user, 2026-11-06)
};

// Wording of the rain request in ברכת השנים: Ashkenaz "ותן טל ומטר" /
// "ותן ברכה", Sefard "ברך עלינו" / "ברכנו" (Calendar::getRainRequest()).
enum class Nusach : int {
    Ashkenaz = 0,
    Sefard = 1
};

// When an event on a Hebrew date starts and ends: with the Hebrew day (at the
// rollover - צאת הכוכבים by default) or at midnight. Gregorian dates always
// change at midnight. Decided 2026-11-01: the user chooses, default Hebrew day.
enum class EventDayChange : int {
    WithHebrewDay = 0,
    Midnight = 1
};

// A yahrzeit from a common year's Adar, in a leap year (2026-12-12 - the user: "follow the halacha and the
// minhag"): OC 568:7 - the Shulchan Aruch Adar II (the Sephardi custom), the Rema Adar I (the Ashkenazi
// custom, Hebcal's too), some keep both (the Rema's stringency, the Gra). A family custom, not the prayer
// wording's: nusach Sefard is also the Chassidim's, who follow the Rema. JewishDateEngine::resolveYahrzeit().
enum class AdarYahrzeit : int {
    AdarA = 0,
    AdarB = 1,
    Both = 2
};

// When a timed slide (candle lighting, Havdalah, fast, parasha, Shabbat
// Mevarchim) starts and stops showing - the user's father, 2026-11-08: he
// chooses, defaults = how it always was. Calendar.cpp ("Show windows").
//   Midnight    candles/Havdalah: from midnight starting their day; fast: from
//               midnight of the day before the fast's day; parasha/Mevarchim:
//               from Friday midnight.
//   Evening     the evening before: when the Jewish day starts (the Hebrew-date
//               change setting - sunset / צאת הכוכבים; with "midnight" there,
//               midnight). Parasha: Thursday evening (the Jewish Friday).
//   AllWeek     parasha/Mevarchim only: all week, switching at the end of Shabbat.
//   LikeParasha Mevarchim only: whatever the parasha does.
enum class ShowFrom : int { Midnight = 0, Evening = 1, AllWeek = 2, LikeParasha = 3 };
//   AtTime      until its own time: the lighting, Havdalah, the fast's end;
//               parasha/Mevarchim: Havdalah at the end of Shabbat.
//   Midnight    until the midnight after it.
enum class ShowUntil : int { AtTime = 0, Midnight = 1 };
struct ShowSpan {
    ShowFrom  from;
    ShowUntil until;
    bool      tomorrow;   // candles/Havdalah: "מחר" before the time when shown the day before
};
// The "from" choices each slide offers (bits of ShowFrom); any other saved
// value goes back to the default (Storage::clampConfig()).
static constexpr unsigned showFromBit(ShowFrom f) { return 1u << (int)f; }
static constexpr unsigned SHOW_FROM_TIMED     = showFromBit(ShowFrom::Midnight) | showFromBit(ShowFrom::Evening);   // candles, Havdalah, fast
static constexpr unsigned SHOW_FROM_PARASHA   = SHOW_FROM_TIMED | showFromBit(ShowFrom::AllWeek);
static constexpr unsigned SHOW_FROM_MEVARCHIM = SHOW_FROM_PARASHA | showFromBit(ShowFrom::LikeParasha);
static constexpr ShowSpan CANDLE_SHOW_DEFAULT   = { ShowFrom::Midnight,    ShowUntil::Midnight, true };
static constexpr ShowSpan HAVDALAH_SHOW_DEFAULT  = { ShowFrom::Midnight,    ShowUntil::Midnight, true };
static constexpr ShowSpan FAST_SHOW_DEFAULT      = { ShowFrom::Midnight,    ShowUntil::Midnight, true };
static constexpr ShowSpan PARASHA_SHOW_DEFAULT   = { ShowFrom::AllWeek,     ShowUntil::AtTime,   true };
static constexpr ShowSpan MEVARCHIM_SHOW_DEFAULT = { ShowFrom::LikeParasha, ShowUntil::AtTime,   true };

// Default Mode Constants
// The Hebrew day changes at צאת הכוכבים (after Shabbat/Yom Tov: at Havdalah) -
// the user's father, 2026-10-20 (see Calendar.cpp, applyZmanimPayload).
static constexpr RolloverMode ROLLOVER_MODE_DEFAULT = RolloverMode::Tzeit;
static constexpr RotationMode ROTATION_MODE_DEFAULT = RotationMode::Alternating;
static constexpr OmerMode     OMER_MODE_DEFAULT     = OmerMode::ShortText;
static constexpr Nusach       NUSACH_DEFAULT        = Nusach::Ashkenaz;
static constexpr EventDayChange EVENT_DAY_CHANGE_DEFAULT = EventDayChange::WithHebrewDay;
static constexpr AdarYahrzeit ADAR_YAHRZEIT_DEFAULT = AdarYahrzeit::AdarA;   // the Ashkenazi custom (Rema), as Hebcal
// A saved number back to the choice (anything else: the default)
inline AdarYahrzeit adarYahrzeitOf(int v) {
    return v == 1 ? AdarYahrzeit::AdarB : v == 2 ? AdarYahrzeit::Both : ADAR_YAHRZEIT_DEFAULT;
}

// ─── Message content types (order + frequency) ─────────────────────────────
//
// Each type on the clock's rotating message list has a display ORDER (its
// position in AppConfig::contentOrder - drag-and-drop reorderable in the web
// UI) and a FREQUENCY (AppConfig::contentFrequency[type], indexed by the enum
// value below): 0 = never show, N = show on every Nth "round". A round is one
// full messageDwellSec-length cycle (see MessageAggregator.cpp) - the same
// round length is used for both Alternating and SingleScroll rotation modes,
// so frequency behaves consistently regardless of which mode is active.
enum class ContentType : uint8_t {
    Events = 0,
    Candle,
    Havdalah,
    Holiday,
    Mevarchim,
    Parasha,
    Omer,
    DafYomi,
    MishnaYomit,
    HebrewDate,
    GregorianDate,
    Fast,                // Fast start/end times, day before through the night after
    PrayerSwitch,        // משיב הרוח (22 Tishrei) / מוריד הטל (15 Nisan), around the switch day
    COUNT
};

// String keys used in config.json / the web API - index-matched to ContentType.
// Defined in Storage.cpp (extern, not `inline`, since this toolchain doesn't
// reliably build with C++17 inline-variable support).
extern const char* const CONTENT_TYPE_KEYS[(int)ContentType::COUNT];


// =============================================================================
// DISPLAY PINS  (SPI → NV3041A via 40-pin FPC breakout)
// =============================================================================
//   FPC Pin (Display) → ESP32-S3 GPIO
//   ---------------------------------------------------------------------------
//   Pin 6  (IOVCC)    → 3.3V     (I/O Power)
//   Pin 7  (VCI)      → 3.3V     (Analog Power)
//   Pin 9  (SPI_CS)   → GPIO 8   (Chip Select)
//   Pin 10 (SPI_SCL)   → GPIO 9   (SPI Clock)
//   Pin 13 (SPI_SDA)   → GPIO 10  (SPI MOSI)
//   Pin 11 (SPI_RS)    → GPIO 11  (Register Select / DC)
//   Pin 15 (RESET)     → GPIO 14  (Hardware Reset)
//   Pin 38 (IM0)       → 3.3V     (SPI Mode Select)
//   Pin 39 (IM1)       → GND      (SPI Mode Select)
//   Pin 40 (SPI4W)     → 3.3V     (Must be tied HIGH for 4-wire mode)
//   Pins 5, 16, 37     → GND
//
// Backlight - NOT driven from a GPIO directly (12 LEDs, up to 180 mA):
//   5V → MOSFET module VIN+ and → 12 Ω 1 W resistor → Pin 33 (LED-A);
//   Pins 34-36 (LED-K) → module OUT-; board GND → module VIN- and GND;
//   GPIO 13 (TFT_BL) → module TRIG/PWM; OUT+ empty. Module: "15A 400W
//   MOSFET trigger switch driver" (dual MOSFET), since 2026-11-04.
//   The MOSFET switches the LED return to GND (low-side), so PWM duty =
//   brightness. The LR7843 module before it was only half on at 4.4 V
//   (1.2 V lost, 45 mA instead of ~140, flicker) - see CLAUDE.md, "Backlight".
// Full wiring table (connector by connector, incl. the FPC breakout's
// header pin numbers): docs/hardware/ESP32_S3_Clock_Master_Wiring_Matrix_Pinout.docx

static constexpr uint8_t TFT_CS   = 8;
static constexpr uint8_t TFT_SCLK = 9;
static constexpr uint8_t TFT_MOSI = 10;
static constexpr uint8_t TFT_DC   = 11;
static constexpr uint8_t TFT_RST  = 14;
static constexpr uint8_t TFT_BL   = 13;
// FPC pin 8 (TE, tearing effect) -> GPIO 12 (header pin 33), wired
// 2026-10-25; times each frame since 2026-10-26: see CLAUDE.md, "Scroll tearing".
static constexpr uint8_t TFT_TE   = 12;

// Physical panel resolution
static constexpr uint16_t TFT_WIDTH  = 480;
static constexpr uint16_t TFT_HEIGHT = 128;

// SPI clock to the panel. Only 80 MHz / n is possible (40, 26.7, 20, 16...);
// anything else is rounded down. 40 MHz since 2026-10-17, once the wiring
// was permanent: a full frame now takes ~30 ms to send instead of ~55 ms
// at 20 MHz. (Back on the earlier temporary wiring, 40 MHz left the screen
// blank - if that ever happens again, suspect the wiring and drop to 20.)
// (A live speed switch in Settings -> Advanced never took effect and was
// removed 2026-10-26 - changing the speed means changing it here and reflashing.)
// 80 MHz since 2026-10-26 (the chip datasheet allows a 12.5 ns write cycle,
// docs/hardware/NV3041A_chip_datasheet_V1.2 8.3.2): picture clean (user),
// whole frame 23.4 ms instead of 35.8 ms. The live speed switch in Advanced
// never took effect (frames equally long at 20/40/80 MHz) - only this value counts.
static constexpr uint32_t TFT_SPI_HZ = 80000000UL;

// Backlight PWM (LEDC), all in hardware. 12 bits (2026-10-29, was 8): the
// dark end needs fine steps - 1/255 was already a visible jump in a dark room.
// The ESP32-S3 allows at most 13 bits at 5 kHz (80 MHz / 5 kHz / 2^bits >= 1);
// finer would be pointless anyway - the shortest pulses are shorter than the
// MOSFET module switches. Settings are in % (BrightnessManager), not duty.
static constexpr uint32_t BACKLIGHT_PWM_HZ   = 5000;
static constexpr uint8_t  BACKLIGHT_PWM_BITS = 12;
static constexpr uint32_t BACKLIGHT_DUTY_MAX = (1u << BACKLIGHT_PWM_BITS) - 1;


// =============================================================================
// BH1750 LIGHT SENSOR PINS  (I2C)
// =============================================================================
//   VCC        → 3.3V
//   GND        → GND
//   BH1750 SDA → GPIO 1  (I2C data)   -- moved from GPIO 4 to rule out that pin/header section
//   BH1750 SCL → GPIO 2  (I2C clock)  -- moved from GPIO 5, same reason
//   ADD pin    → GND  (I2C address 0x23)
//
// GPIO 1/2 sit on the DevKitC-1's right-hand header (J3), physically opposite
// the display wiring (which lives on the left header, GPIO 8-14) - easier to
// wire, and a clean test of whether GPIO 4/5 themselves were ever the fault.

static constexpr uint8_t BH1750_SDA  = 1;
static constexpr uint8_t BH1750_SCL  = 2;
static constexpr uint8_t BH1750_ADDR = 0x23;


// =============================================================================
// VISIBLE WINDOW CALIBRATION DEFAULTS
// =============================================================================
//
// The full display is 480×128, but only a 89×15 mm window shows through the
// physical enclosure. These are the measured defaults — fine-tune via Web UI.
//
// WHY ARE THESE IN CONFIG.H AND STORED IN APPCONFIG / config.json?
//   Because they are user-configurable settings that must survive reboots.
//   Storage is the persistence layer for ALL settings, not just "network" ones.
//   DisplayManager reads calibration from AppConfig (loaded by Storage).
//   There is NO separate calib.json — calibration is part of config.json.

// The final, closed box (2026-11-04): the window calibrated by the user on it.
static constexpr int DEFAULT_CALIB_X = 0;
static constexpr int DEFAULT_CALIB_Y = 31;
static constexpr int DEFAULT_CALIB_W = 475;
static constexpr int DEFAULT_CALIB_H = 97;
// "Tear lines" in calibration: each frame starts this long after the panel's
// TE pulse (Display.cpp waitForTe()), which places the two still tear lines.
// 10.8 ms: set by the user on the final box (2026-11-04, window y31 h97, 80
// MHz); the letters are clear, the tails of ן ך and pictures' edges may tear
// (accepted). A different window moves them - retune with the slider.
static constexpr int DEFAULT_CALIB_TEAR_US = 10800;

// Font is pre-baked at 32×64 px per glyph — no runtime scaling.  See Font.h.


// =============================================================================
// WI-FI & NETWORK
// =============================================================================

#define PROJECT_NAME_DEFAULT         "JewishClock"
#define AP_SSID_PREFIX               "JewishClock-"
// The clock's own Wi-Fi (setup mode and normal operation) - a network WE make:
// always WPA2 with a password, never open (the user, 2026-11-13). Either fixed
// here, or "" = every clock makes its own at its first start, at random, and keeps
// it (since 2.2.1: the family's clock copied its printed one into its settings with
// 2.2.0, and keeps it there) (AppConfig::
// apPassword; shown on its setup screen and in Settings) - the clean copy
// (utils/clean/snapshot.py writes "" here; a published password would open
// every clock built from it). WPA2 wants 8-63 characters (a shorter one would
// silently leave the clock without its own Wi-Fi: AP.cpp refuses it).
#ifndef AP_PASSWORD_DEFAULT
#define AP_PASSWORD_DEFAULT          ""
#endif
static constexpr int AP_OWN_PASSWORD_CHARS = 10;   // made at random: ~49 bits
static constexpr char AP_OWN_PASSWORD_LETTERS[] = "abcdefghjkmnpqrstuvwxyz23456789";   // no 0/O, 1/l/i: read off the screen, typed on a phone
// (8 to 63 characters: AP_PASSWORD_MIN/MAX_CHARS in LIMITS, checked against the default there)


// =============================================================================
// NTP TIME SERVERS
// =============================================================================
// Default server list for config.json. Sync policy (step/slew/ignore
// thresholds, intervals): see TUNABLES in NTPManager.cpp. The clock uses one
// at a time and moves on to the next when it doesn't answer. Three operators,
// so one's outage doesn't stop the clock (the user, 2026-11-12/13): the
// volunteer pool, then two companies' worldwide networks (Google spreads leap
// seconds over a day - under a second off then, invisible on a minutes clock).
// Was pool / il.pool / cloudflare, but the page saved only the first.

#define NTP_SERVER_1         "pool.ntp.org"
#define NTP_SERVER_2         "time.cloudflare.com"
#define NTP_SERVER_3         "time.google.com"


// =============================================================================
// BRIGHTNESS CONTROL
// =============================================================================

// All in perceived % (0 = backlight off) - see BrightnessManager.h.
#define BRIGHT_PCT_DEFAULT        80      // manual brightness
#define NIGHT_PCT_DEFAULT         5.0f    // light sensor: faintest (dark room)
#define DAY_PCT_DEFAULT           90.0f   // light sensor: brightest (light room)
// Room light in % (log scale, BrightnessManager::lightPct()): the room's dark
// and light edges until set or learned (20% = 1 lux, 80% = 1000 lux).
#define ROOM_DARK_PCT_DEFAULT     20.0f
#define ROOM_LIGHT_PCT_DEFAULT    80.0f
#define LEARN_ROOM_LIGHT_DEFAULT  true


// =============================================================================
// AMBIENT LIGHT SENSOR (BH1750)
// =============================================================================
// Pins and address: see BH1750 LIGHT SENSOR PINS above.

#define USE_LIGHT_SENSOR_DEFAULT   false


// =============================================================================
// DISPLAY / MESSAGE BEHAVIOR DEFAULTS
// =============================================================================

#define SCROLL_SPEED_DEFAULT       3
#define MESSAGE_DWELL_SEC_DEFAULT  5
#define MESSAGE_SEPARATOR_DEFAULT  " * "

// Proportional-font spacing (see Font.cpp) - gap in pixels after a glyph's
// own ink, added on top of its natural width.
#define FONT_CHAR_GAP_DEFAULT      3   // Between letters within a word.
#define FONT_WORD_GAP_DEFAULT      14  // The space character's own advance (word-to-word gap).
#define FONT_WIDTH_SCALE_DEFAULT   100 // Percent of each glyph's natural ink width to draw at (100 = unchanged).


// =============================================================================
// LANGUAGE
// =============================================================================

#define LANG_EN       "en"
#define LANG_HE       "he"
#define LANG_NL       "nl"
#define LANG_DEFAULT  LANG_EN

#define DEFAULT_TZ_POSIX "IST-2IDT,M3.4.4/26,M10.5.0" // Israel Standard/Daylight Time

// =============================================================================
// JEWISH CALENDAR DEFAULTS
// =============================================================================

#define DEFAULT_LATITUDE   31.7683f
#define DEFAULT_LONGITUDE  35.2137f
#define DEFAULT_IN_ISRAEL  true

// Rain/dew prayer slide: shown this many days before and after the switch
// day (0, 1 or 2). 0 = only on the switch day itself, as the plain phrase.
#define SWITCHOVER_DISPLAY_DAYS     2

#define SHOW_DAF_YOMI_DEFAULT      false
#define SHOW_MISHNA_YOMIT_DEFAULT  false
#define SHOW_MEVARCHIM_DEFAULT     true


// =============================================================================
// STORAGE PATHS
// =============================================================================
//
// All persistent settings live in /config.json.
// Personal events live in /events.json.
//
// There is NO separate /calib.json — calibration is part of /config.json.
// (FS_CALIB_PATH was removed; it was dead code that was never read or written.)

#define FS_CONFIG_PATH  "/config.json"
#define FS_EVENTS_PATH  "/events.json"
// Deleted events (the recycle bin, 2026-11-07): restorable until emptied.
#define FS_DELETED_EVENTS_PATH "/deleted_events.json"
// Where the clock asks for new versions (OnlineUpdate.h): the public repository's latest release.
// The repository is named once, here: the manual, the release script and the feed check read it.
// Since 2.2.2 (2026-12-03, the user): the public project itself - its release pages carry the package
// too. Until 2.2.1 it was the separate JewishClock-Updates; 2.2.2 is the bridge put there, then it goes.
#define UPDATE_FEED_REPO "AzariaElburg/JewishClock"
#define UPDATE_FEED_URL "https://api.github.com/repos/" UPDATE_FEED_REPO "/releases/latest"
// Update emails (UpdateMail.h, 2026-11-27): the Google Apps Script web app in the jewishclock.updates
// Gmail account (utils/mail_script/Code.gs) that mails a clock's owner. Not a secret: the script guards
// itself (codes, a key per clock, daily limits). Redeployed as a new version, this stays the same.
#define UPDATE_MAIL_URL "https://script.google.com/macros/s/AKfycbyxfIjJUjZ3TDSAJ0kzdSOqvYquDPfMyqILCwSRrdhFo5ePx_qTaan16GQmDL2MuDMK/exec"
// Is the internet there, when a time server is silent? (NetHealth.h) A tiny answer (HTTP 204) - the
// connectivity check phones use; plain HTTP (no TLS handshake to pay for a yes/no).
#define CONNECTIVITY_CHECK_URL "http://connectivitycheck.gstatic.com/generate_204"
// Its one right answer (that is what the URL is for): anything else - a login page, a filter, the
// router's own page - answered in the internet's place, so the internet is not there.
#define CONNECTIVITY_CHECK_CODE 204
// The internet check's ping (NetHealth.h, 2026-12-14): well-known fixed addresses that answer ping - Google's, Cloudflare's
// and Quad9's public name servers. By address: no name service needed. One reply = the internet is there.
#define INTERNET_PING_ADDRESSES { "8.8.8.8", "1.1.1.1", "9.9.9.9" }
// Do names work? Well-known names asked of the clock's name servers (the network's, then the backups below), in
// turn: the first real answer decides.
#define NAME_CHECK_NAMES { "connectivitycheck.gstatic.com", "one.one.one.one", "dns.google" }
// Backup name servers (2026-12-18, the user: the family can't restart the home's router, so the clock carries on by
// itself): Google's and Cloudflare's public DNS, asked when the network's own doesn't answer (NetProbe.h
// addBackupNameServers()). Exactly two: lwIP's second slot (when the network gives only one) and its third.
#define BACKUP_NAME_SERVERS { "8.8.8.8", "1.1.1.1" }
#define TIME_SEEN_PATH  "/time_seen.txt"            // NTPManager: the latest real time seen (NTP era pivot)
#define UPDATE_FAILED_PATH "/update_failed.txt"   // Updater: an update that went back by itself (shown until "OK, seen")
#define TEXT_NOTES_PATH "/text_notes.json"         // Storage: texts found too long in the clock's files - said until changed
#define FEED_MISSING_PATH "/feed_missing.txt"      // OnlineUpdate: the local day the update feed was first found not there
#define NIGHT_TRY_PATH "/night_install_try.txt"    // OnlineUpdate: when the last automatic (night) install was tried - across the restart it makes
#define ONLINE_FAILED_PATH "/online_install_failed.txt"   // OnlineUpdate: the last install from the internet that failed - version, when, why, seen
// The chip's NVS area the clock keeps its own values in (not LittleFS: kept by a factory reset, an update and uploadfs;
// never in a backup). Keys: Access "accessKey", UpdateMail "mailId", Storage "cfgFailing" / "cfgLost" - each at most 15 letters.
#define CLOCK_NVS_NAMESPACE "jclock"
#define NTP_TROUBLE_PATH "/ntp_trouble.json"       // NTPManager: time servers "not recommended" (failed with the internet there)
#define MAIL_QUEUE_PATH "/mail_queue.txt"          // UpdateMail: an update email still to send (kept until it went)
#define MAIL_STOPPED_PATH "/mail_stopped.json"     // UpdateMail: emails stopped elsewhere (the link in one) - said until put right
#define PROBLEMS_PATH "/problems.json"             // Problems.h: what Settings lists - counts, times, reasons, seen
#define SERVER_WAITS_PATH "/server_waits.json"     // ServerWaits.h: servers' "wait" (Retry-After, kiss-o'-death...) - across restarts

// Event pictures: a shared library, FS_IMAGE_DIR/<id>.bmp - see ImageLibrary.h.
#define FS_IMAGE_DIR    "/images"
inline String imagePath(const char* imageId) { return String(FS_IMAGE_DIR "/") + imageId + ".bmp"; }
// Waiting area for an update's web files (Updater.cpp).
#define FS_UPDATE_DIR    "/upd"
// The family's replacements for the clock's own pictures (/IMG/<name>.bmp ->
// FS_CUSTOM_DIR/<name>.bmp; Settings > Pictures, 2026-10-21). The clock's own
// stay as the defaults; MessageAggregator's builtinImage() picks.
#define FS_CUSTOM_DIR    "/custom"
inline String customImagePath(const char* name) { return String(FS_CUSTOM_DIR "/") + name + ".bmp"; }
// The diagnostic log (DiagnosticLog.cpp), in a folder of its own since
// 2026-10-25: in the root folder, every log line grew the root's change
// list, and every ~9 lines LittleFS compacted it - ~250 ms of flash work,
// a visible screen hitch.
#define FS_LOG_DIR       "/log"
// The hourly health record (HealthRecord.h, 2026-12-21): numbers about memory, storage, network and timing, one table
// row per clock hour (its first line names the columns); the second file is the previous table, kept whole when the
// columns changed. How long and how big: HealthRecord.cpp TUNABLES. In FS_LOG_DIR: isClockDataPath() below already covers
// the folder - an update never removes them, a factory reset does, and uploadfs wipes them with the rest (the
// sync script carries them across, like the log).
#define HEALTH_RECORD_PATH     FS_LOG_DIR "/health_record.txt"
#define HEALTH_RECORD_OLD_PATH FS_LOG_DIR "/health_record.old.txt"
// Files the clock could not read (settings, events, the recycle bin), moved here instead of being
// written over (FileTools::setAside(), 2026-12-02): kept for whoever repairs them by hand - the
// sync script and the USB rescue tool fetch them.
#define FS_UNREADABLE_DIR "/unreadable"
// Those Settings' "OK, seen" was given for (one path a line) - until 2026-12-06 (Problems.h keeps it since):
// read once by the first start of a version after it (Storage carriedOver), then removed.
#define FS_UNREADABLE_SEEN_PATH "/unreadable_seen.txt"

// The clock's own data - every file it creates itself, and the folders it
// owns - as opposed to the web files that come from Data/ / an update. An
// update never writes or removes these (it removes every OTHER file its
// version doesn't list - Updater.cpp), and they don't count as web files in
// ImageLibrary's room check. A new file the firmware writes must be added
// here, or the next update deletes it.
// Temp files kept per request (WebUI.cpp - two at once never share one, 2026-12-04/05): <base>-<n>.<ext>
#define FS_BACKUP_TMP_BASE        "/backup_tmp"       // GET /api/backup's answer, streamed from it
#define FS_IMAGE_UPLOAD_TMP_BASE  "/upload_image"     // a picture being received
#define FS_CUSTOM_UPLOAD_TMP_BASE "/upload_custom"    // an icon being received
inline bool isClockDataPath(const String& p) {
    for (const char* b : { FS_BACKUP_TMP_BASE, FS_IMAGE_UPLOAD_TMP_BASE, FS_CUSTOM_UPLOAD_TMP_BASE }) {
        if (p.startsWith(String(b) + "-")) return true;
    }
    static const char* const files[] = {
        FS_CONFIG_PATH, FS_EVENTS_PATH, FS_DELETED_EVENTS_PATH,
        "/jewish_calendar_data.json",
        TIME_SEEN_PATH, UPDATE_FAILED_PATH, TEXT_NOTES_PATH, FEED_MISSING_PATH, NIGHT_TRY_PATH, ONLINE_FAILED_PATH, NTP_TROUBLE_PATH, MAIL_QUEUE_PATH, MAIL_STOPPED_PATH,
        FS_UNREADABLE_SEEN_PATH, PROBLEMS_PATH, SERVER_WAITS_PATH,
        HEALTH_RECORD_PATH, HEALTH_RECORD_OLD_PATH,   // (inside FS_LOG_DIR, which the folder test below covers - named here too: a file moved out of it stays safe)
    };
    for (const char* f : files) {
        if (p.equalsIgnoreCase(f) || p.equalsIgnoreCase(String(f) + ".tmp")) return true;   // + writeJsonAtomic()'s temp file
    }
    for (const char* d : { FS_IMAGE_DIR, FS_UPDATE_DIR, FS_CUSTOM_DIR, FS_LOG_DIR, FS_UNREADABLE_DIR }) {
        if (p.equalsIgnoreCase(d) || p.startsWith(String(d) + "/")) return true;
    }
    return false;
}


// =============================================================================
// LIMITS - what a setting or an event may be
// =============================================================================
// Defined here once (2026-11-07). The clock keeps every value inside them
// (Storage::clampConfig() after each load and change; events when saved or
// imported) and sends them to the page (GET /api/limits), which sets its
// sliders, boxes and checks from that reply - the page and the tests hold no
// copies. What depends on each one, and what a much larger or smaller value
// would do: docs/limits.md. The static_asserts below fail the build when a
// change breaks a relation between values.
struct IntRange { int lo, hi; };
static constexpr bool inRange(IntRange r, long v) { return v >= r.lo && v <= r.hi; }
static constexpr int  clampTo(IntRange r, long v) { return v < r.lo ? r.lo : v > r.hi ? r.hi : (int)v; }

static constexpr IntRange PERCENT_RANGE           = { 0, 100 };   // brightness and room-light %
static constexpr IntRange MESSAGE_DWELL_SEC_RANGE = { 2, 60 };
static constexpr IntRange SCROLL_SPEED_RANGE      = { 1, 10 };    // px per frame
// The display window: inside the screen (Display.cpp draws only there).
static constexpr IntRange CALIB_X_RANGE = { 0, TFT_WIDTH - 1 };
static constexpr IntRange CALIB_Y_RANGE = { 0, TFT_HEIGHT - 1 };
static constexpr IntRange CALIB_W_RANGE = { 16, TFT_WIDTH };      // X moves so that X + W <= TFT_WIDTH (clampConfig)
static constexpr IntRange CALIB_H_RANGE = { 16, TFT_HEIGHT };     // Y moves so that Y + H <= TFT_HEIGHT; also the pictures' height
// One panel redraw is ~15.5 ms (CLAUDE.md "Scroll tearing"): a later start
// is the same as an earlier one in the next redraw. Was 0..20000 in the clock
// and 0..15500 on the page until 2026-11-07.
static constexpr IntRange CALIB_TEAR_US_RANGE = { 0, 15500 };
static constexpr IntRange PRAYER_SWITCH_DAYS_RANGE = { 0, 2 };
// A content row: 0 = Off, N = every Nth round (ContentType above; the page's choices).
static constexpr IntRange CONTENT_FREQUENCY_RANGE = { 0, 4 };
// A place on Earth (a fact, not ours to move): every way a place comes in - typed, looked up from the
// IP, the clock's own file - is checked here (2026-12-11, a code review: only a typed one was).
static constexpr float LATITUDE_MAX_DEGREES  = 90.0f;
static constexpr float LONGITUDE_MAX_DEGREES = 180.0f;
static inline bool coordinatesValid(float lat, float lon) {   // a NaN fails too
    return lat >= -LATITUDE_MAX_DEGREES && lat <= LATITUDE_MAX_DEGREES && lon >= -LONGITUDE_MAX_DEGREES && lon <= LONGITUDE_MAX_DEGREES;
}
// No page control (config.json / settings import only): generous bounds, so
// a stray value can't make letters overlap or run off by hundreds of px.
static constexpr IntRange FONT_CHAR_GAP_RANGE   = { 0, 30 };
static constexpr IntRange FONT_WORD_GAP_RANGE   = { 0, 80 };
static constexpr IntRange FONT_WIDTH_SCALE_RANGE = { 50, 200 };
// Events. Reminder days: the calendar downloads holiday data for the longest
// reminder of any event (+7 days, Calendar.cpp) - an unlimited one made the
// clock download, keep and search a whole year or more (docs/limits.md).
static constexpr IntRange EVENT_WARN_DAYS_RANGE = { 0, 30 };
// An event's "your own" icon: one emoji, or up to this many letters/signs
// (2026-11-10, the user). The page draws it into a picture the clock shows
// (PersonalEvent::iconImage); more would not fit the icon's square-ish room.
static constexpr int EVENT_ICON_MAX_CHARS = 3;
// Time servers (2026-11-13): this many in the settings, each a host name or IPv4
// address of at most this many characters; at least one must be set.
static constexpr int NTP_SERVER_SLOTS     = 3;
static constexpr int NTP_SERVER_MAX_CHARS = 63;
// Texts typed in (2026-11-13), in bytes of UTF-8: a Hebrew letter is 2, an emoji
// 4 - what the clock stores. A longer one typed or imported is refused, never cut
// (until then strlcpy cut it silently, possibly inside a letter). One already in
// the clock's files that is longer is kept as far as its field holds and said in
// the page until changed. All texts and their limits: Storage::configTextProblems()
// / eventProblems(). The page stops typing at the limit (/api/limits "textBytes").
static constexpr int EVENT_NAME_MAX_BYTES    = 127;   // ~63 Hebrew letters
static constexpr int SEPARATOR_MAX_BYTES     = 15;    // between slides in scroll mode (settings import only)
// The city search (Settings > a Wi-Fi network's place > Search, 2026-12-20): what a person types to find a place -
// at least this many letters, at most this many bytes (the page stops typing there: data-limit-bytes="placeSearch").
// A place's name is never longer (the lookup service's own names are far shorter); the search is not stored.
static constexpr int PLACE_SEARCH_MIN_LETTERS = 2;
static constexpr int PLACE_SEARCH_MAX_BYTES   = 60;
static_assert(PLACE_SEARCH_MIN_LETTERS >= 1 && PLACE_SEARCH_MIN_LETTERS * 4 <= PLACE_SEARCH_MAX_BYTES,
              "the city search must have room for its shortest accepted text (4 bytes a letter at most)");
// Wi-Fi: a network name is at most 32 bytes (802.11). A password is the home
// network's business - no minimum (open networks have none, old WEP ones 5 or 13);
// at most 64, all the Wi-Fi driver takes (STA.cpp: 63 letters or a 64-digit key).
static constexpr int WIFI_SSID_MAX_BYTES     = 32;
static constexpr int WIFI_PASSWORD_MAX_CHARS = 64;
// The clock's OWN Wi-Fi password (Settings > Change, 2026-11-15): WPA2's passphrase,
// 8 to 63 characters, plain ASCII only (32..126) - phones type it, and the radio
// refuses anything else (no own Wi-Fi at all). Storage::apPasswordProblem().
static constexpr int AP_PASSWORD_MIN_CHARS   = 8;
static constexpr int AP_PASSWORD_MAX_CHARS   = 63;
// Update emails (UpdateMail.h): an email address - RFC 5321's longest (254); the code the
// mail service sends (utils/mail_script/Code.gs: 6 digits).
static constexpr int MAIL_ADDRESS_MAX_CHARS  = 254;
static constexpr int MAIL_CODE_DIGITS        = 6;
// The page password of its own (Access.h): as long as a Wi-Fi password may be - 8 to 63 letters.
static constexpr int PAGE_PASSWORD_MIN_CHARS = 8;
static constexpr int PAGE_PASSWORD_MAX_CHARS = 63;
static constexpr uint8_t PAGE_LOCK_OFF = 0, PAGE_LOCK_AP = 1, PAGE_LOCK_OWN = 2;
static_assert(sizeof(AP_PASSWORD_DEFAULT) == 1 || (sizeof(AP_PASSWORD_DEFAULT) - 1 >= AP_PASSWORD_MIN_CHARS &&
              sizeof(AP_PASSWORD_DEFAULT) - 1 <= AP_PASSWORD_MAX_CHARS),
              "the clock's own Wi-Fi needs a password of 8 to 63 characters (or \"\": its own)");
static_assert(AP_OWN_PASSWORD_CHARS >= AP_PASSWORD_MIN_CHARS && AP_OWN_PASSWORD_CHARS <= AP_PASSWORD_MAX_CHARS, "a made password must be a valid one");
// The clock's name is also its own Wi-Fi's name (an SSID) and its .local name;
// only letters and digits are kept (StringTools::normalize), 1 byte each.
static constexpr int PROJECT_NAME_MAX_CHARS  = WIFI_SSID_MAX_BYTES;
// Years an event's date may have: the same span in both calendars (5560 =
// 1799/1800, 5999 = 2238/2239). Why it ends at 2239: 5999 is the last Hebrew
// year of the current thousand, written ה׳תתקצ״ט; Rosh Hashana of autumn 2239
// starts 6000, written with ו׳. The event editor assumes every Hebrew date is
// in the ה׳ thousand - a year typed without it ("תשפ״ז", "787") becomes 5787,
// and only ה׳ years are accepted (index.html parseHebrewYear()). Our own little
// Y2K bug, due in about 200 years; whoever is still running this clock then
// gets to fix it. Only events are limited: the clock's own date writes 6000+
// correctly (JewishDateEngine, "ו׳") and its time was checked up to 2299.
static constexpr IntRange EVENT_GREG_YEAR_RANGE = { 1800, 2239 };
static constexpr IntRange EVENT_HEB_YEAR_RANGE  = { 5560, 5999 };
// Debug time: only years the clock was checked at (CLAUDE.md "Time is 64-bit").
static constexpr IntRange DEBUG_TIME_YEAR_RANGE = { 2000, 2299 };
// Days from 1970-01-01 to a Gregorian date (H. Hinnant's days_from_civil), for
// turning such years into moments at compile time.
static constexpr int64_t daysFromCivil(int y, int m, int d) {
    y -= m <= 2;
    const int64_t era = (y >= 0 ? y : y - 399) / 400;
    const int64_t yoe = y - era * 400;                                   // year of the 400-year era
    const int64_t doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;  // day of the year, from March
    const int64_t doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;           // day of the era
    return era * 146097 + doe - 719468;
}
static_assert(daysFromCivil(1970, 1, 1) == 0 && daysFromCivil(2000, 1, 1) * 86400 == 946684800LL &&
              daysFromCivil(2300, 1, 1) * 86400 == 10413792000LL, "daysFromCivil is wrong");
// The debug time's moments, and the largest offset that can lead from one to another: every way an
// offset comes in is held to it (clampConfig() - the settings save, the file, a restore; 2026-12-11,
// a code review: only /api/debug/time checked, and a huge offset overflowed there).
static constexpr int64_t DEBUG_TIME_MIN_S = daysFromCivil(DEBUG_TIME_YEAR_RANGE.lo, 1, 1) * 86400;
static constexpr int64_t DEBUG_TIME_MAX_S = daysFromCivil(DEBUG_TIME_YEAR_RANGE.hi + 1, 1, 1) * 86400;   // first moment past it
static constexpr int64_t DEBUG_TIME_OFFSET_MAX_S = DEBUG_TIME_MAX_S - DEBUG_TIME_MIN_S;

static_assert(inRange(PERCENT_RANGE, BRIGHT_PCT_DEFAULT) && inRange(PERCENT_RANGE, (long)NIGHT_PCT_DEFAULT) &&
              inRange(PERCENT_RANGE, (long)DAY_PCT_DEFAULT) && inRange(PERCENT_RANGE, (long)ROOM_DARK_PCT_DEFAULT) &&
              inRange(PERCENT_RANGE, (long)ROOM_LIGHT_PCT_DEFAULT), "a brightness default outside 0-100%");
static_assert(inRange(MESSAGE_DWELL_SEC_RANGE, MESSAGE_DWELL_SEC_DEFAULT), "MESSAGE_DWELL_SEC_DEFAULT outside its range");
static_assert(inRange(SCROLL_SPEED_RANGE, SCROLL_SPEED_DEFAULT), "SCROLL_SPEED_DEFAULT outside its range");
static_assert(inRange(CALIB_X_RANGE, DEFAULT_CALIB_X) && inRange(CALIB_Y_RANGE, DEFAULT_CALIB_Y) &&
              inRange(CALIB_W_RANGE, DEFAULT_CALIB_W) && inRange(CALIB_H_RANGE, DEFAULT_CALIB_H) &&
              DEFAULT_CALIB_X + DEFAULT_CALIB_W <= TFT_WIDTH && DEFAULT_CALIB_Y + DEFAULT_CALIB_H <= TFT_HEIGHT,
              "the default display window is not inside the screen");
static_assert(inRange(CALIB_TEAR_US_RANGE, DEFAULT_CALIB_TEAR_US), "DEFAULT_CALIB_TEAR_US outside one panel redraw");
static_assert(inRange(PRAYER_SWITCH_DAYS_RANGE, SWITCHOVER_DISPLAY_DAYS), "SWITCHOVER_DISPLAY_DAYS outside its range");
static_assert(inRange(FONT_CHAR_GAP_RANGE, FONT_CHAR_GAP_DEFAULT) && inRange(FONT_WORD_GAP_RANGE, FONT_WORD_GAP_DEFAULT) &&
              inRange(FONT_WIDTH_SCALE_RANGE, FONT_WIDTH_SCALE_DEFAULT), "a font spacing default outside its range");
static_assert(EVENT_HEB_YEAR_RANGE.lo - EVENT_GREG_YEAR_RANGE.lo == 3760 && EVENT_HEB_YEAR_RANGE.hi - EVENT_GREG_YEAR_RANGE.hi == 3760,
              "the event year ranges no longer cover the same span in both calendars");


// =============================================================================
// HARDWARE REFERENCE
// =============================================================================
//
//  Display:  VIEWE UE039HV-RB40-L009A | 480×128 | NV3041A | SPI 4-wire
//  MCU:      ESP32-S3-DevKitC-1 N16R8 | 16 MB Flash | 8 MB PSRAM
//  Sensor:   BH1750 | I2C | 3.3 V  (wired in; occasional I2C detection failures - see AmbientLight.h)
//  Library:  Arduino_GFX by moononournation

// Pure sanity backstop against a malformed/adversarial events.json claiming
// an absurd element count (e.g. a corrupted file) - NOT an operational
// limit. The real limit is runtime, checked against actual free PSRAM when
// an event is added (see the /api/events upsert handler), since that's the
// resource that actually matters and it adapts to real conditions instead
// of a guessed-in-advance number (EVENTS_PSRAM_*_PCT, TUNABLES in WebUI.cpp).
#define MAX_EVENTS 5000

struct PersonalEvent {
    // 16 lowercase hex digits (a 64-bit value from the ESP32's hardware
    // RNG) + null terminator. Assigned once, server-side, when an event is
    // created; never reused, even after deletion - see generateEventId().
    char id[17];

    char name[128];

    bool  hasGregorian;
    int   gDay, gMonth, gYear;   // gYear 0 = repeat every year
    bool  afterSunset;           // Crucial for anchoring Gregorian births to Hebrew dates

    bool  hasJewish;
    int   jDay, jMonth, jYear;   // jMonth: 1=Tishrei…13=Adar II; jYear 0 = every year
    bool  jAdarA;                // jMonth 6 given as Adar I, without a year (HebrewDate::adarA); file/page key "isAdarI"
    char  icon[32];              // Display icon / emoji
    char  image[12];             // picture shown instead of the icon: ImageLibrary id, "" = none
    // The icon drawn as a picture, when the clock's font can't draw it (an
    // emoji typed as "your own" icon; 2026-11-10): made by the page, an
    // ImageLibrary id. "" = the icon is drawn as text, or is a built-in one.
    char  iconImage[12];
    char  type[32];              // birthday, wedding, yahrzeit, other

    int   warningDays;           // 0 = no early warning; >0 show days before
};

// Grows exactly as large as the number of events actually entered (not a
// fixed worst-case reservation), and lives in PSRAM rather than competing
// with the SRAM that WiFi/TLS/the web server/display need - see
// PsramVector.h. Shared by main.cpp (which owns it), WebUI.cpp (which
// mutates it directly on save/delete), MessageAggregator and Calendar
// (which only read it).
using EventList = PsramVector<PersonalEvent>;

// Wi-Fi networks the clock knows (the owner's, the parents', a spare -
// 2026-10-21); it joins whichever of them it hears strongest.
#define WIFI_NETWORKS 3

// Where a known Wi-Fi network is (2026-10-24). The clock's place follows the
// network it's on: joining a network makes that network's place the active
// one (Location.cpp). Looked up once (ip-api) the first time the clock joins
// a network with no place yet; the user can accept or correct it (search).
// No monthly re-lookup: the place doesn't move, and an IP lookup only
// guesses (often the provider's city) - worse for candle-lighting times.
struct Place {
    bool  set;              // false = not known yet
    bool  confirmed;        // accepted or chosen by the user (else: as looked up)
    char  city[48];
    char  country[48];
    char  countryCode[4];   // ISO 3166-1 alpha-2 lowercase ("il"), from ip-api; "" = unknown
    float lat, lon;
    char  tzid[48];         // IANA zone name ("Europe/London")
    char  tzPOSIX[64];      // its rule, from FS_TZ_TABLE; "" = not in the table
    int   offsetSec;        // UTC offset when chosen - only used without a rule
};
// zone name -> POSIX rule, made by utils/make_tz_table.js
#define FS_TZ_TABLE "/tz.csv"

struct AppConfig {
    // -- Wi-Fi --
    char     projectName[64];        // Device name (used for mDNS hostname as well)
    // Network 1 - the original single network, keys "wifiSSID"/"wifiPassword"
    // as always. Networks 2-3: extraWifi[], keys "wifiSSID2"/"wifiPassword2"
    // etc. Use wifiSsidAt()/wifiPasswordAt() (below) to go through all three.
    char     wifiSSID[64];
    char     wifiPassword[WIFI_PASSWORD_MAX_CHARS + 1];   // Plaintext in RAM; encrypted on flash/backup
    struct { char ssid[64]; char password[WIFI_PASSWORD_MAX_CHARS + 1]; } extraWifi[WIFI_NETWORKS - 1];
    int8_t   wifiLastNetwork;        // the one connected last (0..2), tried first; -1 = none yet
    Place    places[WIFI_NETWORKS];  // where each network is (see Place)

    // -- Location: the active place (the connected network's - Location.cpp) --
    char     locationCountry[64];
    char     locationCity[64];
    float    latitude;
    float    longitude;
    char     tzid[64];               // IANA Timezone (e.g. "Asia/Jerusalem")
    char     tzPOSIX[128];           // POSIX TZ string for DST
    RolloverMode rolloverMode;
    bool     inIsrael;               // Israeli parasha schedule + zmanim rules

    // -- Time --
    bool     use24Hour;
    char     ntpServers[NTP_SERVER_SLOTS][NTP_SERVER_MAX_CHARS + 1];   // "" = slot not used
    int      ntpServerCount;   // always NTP_SERVER_SLOTS since 2026-11-13 (empty slots allowed)
    bool     manualTimeSet;

    // -- Language --
    char     language[4];            // "en" | "he" | "nl"

    // -- Display behavior --
    int64_t  debugTimeOffset;        // Shift from real UTC in seconds (64-bit: tests up to year 2300+)
    RotationMode rotationMode;       
    int      messageDwellSec;        // Seconds per message (alternating mode)
    char     messageSeparator[16];   // Between messages in scroll mode
    int      scrollSpeed;            // Pixels per animation frame
    int      fontCharGapPx;          // Proportional font: px gap between letters within a word
    int      fontWordGapPx;          // Proportional font: px gap between words (space advance)
    int      fontWidthScalePct;      // Proportional font: glyph width, as % of its natural ink width

    // -- Brightness --
    // Perceived % (0 = off) - see BrightnessManager.h. (The time-based night
    // mode and the old raw 0-255 values are gone since 2026-10-29.)
    int      brightPct;              // manual
    bool     useLightSensor;         // follow the room's light (BH1750)
    float    nightPct;               // ... faintest level (at the dark edge and below)
    float    dayPct;                 // ... brightest level (at the light edge and above)
    float    roomDarkPct;            // room light % that counts as dark
    float    roomLightPct;           // room light % that counts as light
    bool     learnRoomLight;         // the two edges follow the room

    // -- Calibration --
    int      calibX, calibY, calibW, calibH;
    int      calibTearUs;            // DEFAULT_CALIB_TEAR_US

    // -- Jewish calendar display toggles --
    bool     showHebrewYear;         // "Show year" in the UI: include the year in TODAY's Hebrew AND Gregorian date slides (other dates/events are unaffected). Name kept for config.json compatibility.
    bool     showShabbatShalom;      // Enabled/Disable "Shabbat Shalom" greeting
    bool     showRoshChodesh;
    bool     showFasts;
    OmerMode omerMode;
    bool     showSpecialShabbat;
    bool     showLiturgical;         // יעלה ויבוא, הלל, אין תחנון…
    bool     showSwitchoverPhrases;  // משיב הרוח, טל ומטר
    int      switchoverWindowDays;   // Rain/dew prayer slide: days before/after the switch day, 0-2 (see SWITCHOVER_DISPLAY_DAYS)
    Nusach   nusach;                 // rain request wording (NUSACH_DEFAULT)
    EventDayChange eventDayChange;   // Hebrew-date events: with the Hebrew day or at midnight
    AdarYahrzeit adarYahrzeit;       // a common year's Adar yahrzeit in a leap year (ADAR_YAHRZEIT_DEFAULT)
    // When each timed slide shows (ShowSpan; *_SHOW_DEFAULT). Config keys:
    // candleFrom/candleUntil/candleTomorrow, havdalah..., fastFrom/fastUntil,
    // parashaFrom/parashaUntil, mevarchimFrom/mevarchimUntil.
    ShowSpan candleShow, havdalahShow, fastShow, parashaShow, mevarchimShow;

    // -- Message content order + frequency (see ContentType in Config.h) --
    uint8_t  contentOrder[(int)ContentType::COUNT];     // Display order, as ContentType values
    uint8_t  contentFrequency[(int)ContentType::COUNT]; // Indexed by ContentType: 0=off, N=every Nth round

    // -- Who may use the web pages (Access.h, 2026-11-28; both off by default) --
    uint8_t  pageLock;        // PAGE_LOCK_OFF / _AP (the clock's own Wi-Fi password) / _OWN (pagePwHash)
    char     pagePwHash[65];  // PBKDF2-HMAC-SHA256 of the own password, hex ("" unless _OWN)
    char     pagePwSalt[33];  // its salt, hex
    bool     screenCode;      // backup, restore, reset, updates... also need a code from the clock's screen

    // -- First-boot flag --
    bool     setupComplete;

    // -- Debugging --
    // Persisted boot-time default only (see LogLevel.h). A live change from
    // the Settings UI applies immediately but, unless explicitly marked to
    // persist, stays RAM-only and reverts to whatever's here on any reboot -
    // this field is what it reverts TO. "none"/"error"/"warn"/"info"/"debug".
    char     logLevel[8];
    // A level set "for 1 hour / day / week" (2026-11-07): the real time
    // (seconds since 1970) it goes back to "info" - kept across restarts.
    // 0 = no end ("always", or nothing timed).
    int64_t  logLevelUntil;
    // Its own Wi-Fi's password (WiFiManager::apPassword()): made once - the compiled-in
    // AP_PASSWORD_DEFAULT, else at random - then kept; Settings' Change replaces it.
    char     apPassword[AP_PASSWORD_MAX_CHARS + 1];
    // New versions from the internet (OnlineUpdate.h): installed at night by themselves
    // when on; updateFeed "" = UPDATE_FEED_URL (another feed: tests only, not on the page).
    bool     autoUpdate;
    char     updateFeed[160];
    // The public key update packages are checked with (UpdateKeyState.h): hex of its DER,
    // "" = none (cleared in Settings: the next update is not validated); written by each
    // firmware the first time it runs (updateKeyBy = that version).
    char     updateKey[200];
    char     updateKeyBy[48];
    // Update emails (UpdateMail.h, 2026-11-27): mailTo = the confirmed address, mailKey = this clock's
    // key from the mail service (proves it is this clock; in backups, never on a page or in Get log),
    // mailPending = an address a code was sent to, waiting for the code. mailService "" = UPDATE_MAIL_URL
    // (another: tests only, not on the page - like updateFeed).
    char     mailTo[MAIL_ADDRESS_MAX_CHARS + 1];
    char     mailKey[80];
    char     mailPending[MAIL_ADDRESS_MAX_CHARS + 1];
    char     mailService[160];
    // Typed on the setup page (no internet yet): send mailPending its code once the clock is online.
    bool     mailAskCode;
};
static_assert(sizeof(AP_PASSWORD_DEFAULT) <= sizeof(AppConfig::apPassword), "AP_PASSWORD_DEFAULT must fit the setting it is copied into");

static_assert(sizeof(PersonalEvent::name) > EVENT_NAME_MAX_BYTES && sizeof(AppConfig::messageSeparator) > SEPARATOR_MAX_BYTES &&
              sizeof(AppConfig::wifiSSID) > WIFI_SSID_MAX_BYTES && sizeof(AppConfig::wifiPassword) > WIFI_PASSWORD_MAX_CHARS &&
              sizeof(AppConfig::projectName) > PROJECT_NAME_MAX_CHARS, "a text limit doesn't fit its field");

// Known Wi-Fi network i (0 .. WIFI_NETWORKS-1); "" = slot empty.
inline char* wifiSsidAt(AppConfig& c, int i)     { return i == 0 ? c.wifiSSID : c.extraWifi[i - 1].ssid; }
inline char* wifiPasswordAt(AppConfig& c, int i) { return i == 0 ? c.wifiPassword : c.extraWifi[i - 1].password; }
inline const char* wifiSsidAt(const AppConfig& c, int i)     { return i == 0 ? c.wifiSSID : c.extraWifi[i - 1].ssid; }
inline const char* wifiPasswordAt(const AppConfig& c, int i) { return i == 0 ? c.wifiPassword : c.extraWifi[i - 1].password; }
// Config keys: "wifiSSID" / "wifiSSID2" / "wifiSSID3" (same for wifiPassword).
inline String wifiConfigKey(const char* base, int i) { return i == 0 ? String(base) : String(base) + String(i + 1); }
