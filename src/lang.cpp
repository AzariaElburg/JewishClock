// =============================================================================
// lang.cpp
// JewishClock - Language string table definitions.
//
// Hebrew strings are stored as UTF-8 byte sequences.
// The display renderer handles RTL automatically when Hebrew codepoints
// are detected.
// =============================================================================

#include "lang.h"
#include <string.h>

// ─── English ──────────────────────────────────────────────────────────────────

static const char* const s_prayerSwitchEveningEn[3] = { "from tonight", "from tomorrow evening", "from the evening after tomorrow" };
static const char* const s_prayerSwitchEveningHe[3] = { "מהערב", "ממחר בערב", "ממחרתיים בערב" };
static const char* const s_prayerSwitchEveningNl[3] = { "vanaf vanavond", "vanaf morgenavond", "vanaf overmorgenavond" };
static const char* const s_prayerSwitchFromEn[3] = { "from Musaf", "from tomorrow", "from the day after tomorrow" };
static const char* const s_prayerSwitchFromHe[3] = { "ממוסף", "ממחר", "ממחרתיים" };
static const char* const s_prayerSwitchFromNl[3] = { "vanaf Musaf", "vanaf morgen", "vanaf overmorgen" };

static const char* const s_gregorianMonthsEn[12] = {
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December"
};

static const char* const s_gregorianMonthsHe[12] = {
    "ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני",
    "יולי", "אוגוסט", "ספטמבר", "אוקטובר", "נובמבר", "דצמבר"
};

static const char* const s_gregorianMonthsNl[12] = {
    "januari", "februari", "maart", "april", "mei", "juni",
    "juli", "augustus", "september", "oktober", "november", "december"
};

static const char* const s_gregorianMonthsShortEn[12] = {
    "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"
};
static const char* const s_gregorianMonthsShortNl[12] = {
    "jan", "feb", "mrt", "apr", "mei", "jun", "jul", "aug", "sep", "okt", "nov", "dec"
};
// Index = month (1 Tishrei ... 13 Adar II); HEBREW_MONTH_LATIN_ADAR_A = a leap year's first Adar
static const char* const s_hebrewMonthsLatin[HEBREW_MONTH_LATIN_ADAR_A + 1] = {
    "", "Tishrei", "Cheshvan", "Kislev", "Tevet", "Shevat", "Adar", "Nisan",
    "Iyar", "Sivan", "Tammuz", "Av", "Elul", "Adar II", "Adar I"
};

const DisplayStrings STRINGS_EN = {
    /* parasha         */ "Parashat",
    /* candleLighting  */ "Candle lighting",
    /* havdalah        */ "Havdalah",
    /* roshChodesh     */ "Rosh Chodesh",
    /* chagSameach     */ "Chag Sameach",
    /* shabbatShalom   */ "Shabbat Shalom",
    /* goodYomTov      */ "Good Yom Tov",
    /* tzomKal         */ "Tzom Kal",
    /* omerDay         */ "Day %d of the Omer",
    /* dafYomi         */ "Daf Yomi",
    /* mishnaYomit     */ "Mishna Yomit",
    /* birthday        */ "Birthday",
    /* yahrzeit        */ "Yahrzeit",
    /* anniversary     */ "Anniversary",
    /* omerOf          */ "of the Omer",
    /* omerIn          */ "in",
    /* daySingular     */ "day",
    /* dayPlural       */ "days",
    /* whichAre        */ "which are",
    /* weekSingular    */ "week",
    /* weekPlural      */ "weeks",
    /* plus            */ "+",
    /* fastLabel       */ "Fast",
    /* tomorrow        */ "tomorrow",
    /* dayAfterTomorrow */ "day after tomorrow",
    /* until           */ "until",
    /* seudaMafseket   */ "Pre-fast meal until",
    /* gregorianMonths */ s_gregorianMonthsEn,
    /* prayerSwitchFrom */ s_prayerSwitchFromEn,
    /* prayerSwitchEvening */ s_prayerSwitchEveningEn,
    /* movedInsteadOf  */ "instead of",
    /* movedFor        */ "for",
    /* gregorianMonthsShort */ s_gregorianMonthsShortEn,
    /* hebrewMonthsLatin */ s_hebrewMonthsLatin,
};

// ─── Hebrew (UTF-8) ───────────────────────────────────────────────────────────
// Each string is valid UTF-8.  RTL rendering is handled by DisplayManager.

const DisplayStrings STRINGS_HE = {
    /* parasha         */ "פרשת",
    /* candleLighting  */ "הדלקת נרות",
    /* havdalah        */ "הבדלה",
    /* roshChodesh     */ "ראש חודש",
    /* chagSameach     */ "חג שמח",
    /* shabbatShalom   */ "שבת שלום",
    /* goodYomTov      */ "יום טוב",
    /* tzomKal         */ "צום קל",
    /* omerDay         */ "יום %d לעומר",
    /* dafYomi         */ "דף יומי",
    /* mishnaYomit     */ "משנה יומית",
    /* birthday        */ "יום הולדת",
    /* yahrzeit        */ "יארצייט",
    /* anniversary     */ "יום נישואין",
    /* omerOf          */ "לעומר",
    /* omerIn          */ "בעוד",
    /* daySingular     */ "יום",
    /* dayPlural       */ "ימים",
    /* whichAre        */ "שהם",
    /* weekSingular    */ "שבוע",
    /* weekPlural      */ "שבועות",
    /* plus            */ "+", // +
    /* fastLabel       */ "צום",
    /* tomorrow        */ "מחר",
    /* dayAfterTomorrow */ "מחרתיים",
    /* until           */ "עד",
    /* seudaMafseket   */ "סעודה מפסקת עד",
    /* gregorianMonths */ s_gregorianMonthsHe,
    /* prayerSwitchFrom */ s_prayerSwitchFromHe,
    /* prayerSwitchEvening */ s_prayerSwitchEveningHe,
    /* movedInsteadOf  */ "במקום",
    /* movedFor        */ "במקום",
    /* gregorianMonthsShort */ nullptr,   // "29.2"
    /* hebrewMonthsLatin */ nullptr,      // in Hebrew letters
};

// ─── Dutch ────────────────────────────────────────────────────────────────────

const DisplayStrings STRINGS_NL = {
    /* parasha         */ "Parasja",
    /* candleLighting  */ "Kaarsjes aansteken",
    /* havdalah        */ "Havdala",
    /* roshChodesh     */ "Rosj Chodeesj",
    /* chagSameach     */ "Chag Sameach",
    /* shabbatShalom   */ "Sjabbat Sjalom",
    /* goodYomTov      */ "Goed Joem Tov",
    /* tzomKal         */ "Tzom Kal",
    /* omerDay         */ "Dag %d van de Omer",
    /* dafYomi         */ "Daf Jomi",
    /* mishnaYomit     */ "Misjna Jomit",
    /* birthday        */ "Verjaardag",
    /* yahrzeit        */ "Jahrzeit",
    /* anniversary     */ "Trouwdag",
    /* omerOf          */ "van de Omer",
    /* omerIn          */ "over",
    /* daySingular     */ "dag",
    /* dayPlural       */ "dagen",
    /* whichAre        */ "die zijn",
    /* weekSingular    */ "week",
    /* weekPlural      */ "weken",
    /* plus            */ "+",
    /* fastLabel       */ "Vasten",
    /* tomorrow        */ "morgen",
    /* dayAfterTomorrow */ "overmorgen",
    /* until           */ "tot",
    /* seudaMafseket   */ "Laatste maaltijd tot",
    /* gregorianMonths */ s_gregorianMonthsNl,
    /* prayerSwitchFrom */ s_prayerSwitchFromNl,
    /* prayerSwitchEvening */ s_prayerSwitchEveningNl,
    /* movedInsteadOf  */ "in plaats van",
    /* movedFor        */ "i.p.v.",
    /* gregorianMonthsShort */ s_gregorianMonthsShortNl,
    /* hebrewMonthsLatin */ s_hebrewMonthsLatin,
};

// ─── Lookup ───────────────────────────────────────────────────────────────────

const DisplayStrings& getStrings(const char* langCode) {
    if (langCode && strcmp(langCode, LANG_HE) == 0) return STRINGS_HE;
    if (langCode && strcmp(langCode, LANG_NL) == 0) return STRINGS_NL;
    return STRINGS_EN;  // Default
}
