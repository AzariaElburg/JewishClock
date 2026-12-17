#pragma once
#include <Arduino.h>
#include <ArduinoJson.h>

// The problems the clock finds by itself - Settings' "Something is wrong" box and the screen's
// "Error - see Settings" (2026-12-06, the user's design). One record per kind of problem, kept here for
// every module, across restarts (PROBLEMS_PATH):
//   - every occurrence counted since the last "OK, seen", with the first and last time, and each
//     different reason with its own count and last time - Settings shows "3 times, first .. last ..",
//     and with several reasons lists each one before "OK, seen all";
//   - "OK, seen" covers every occurrence the page showed: it names the record's number (tag), new at
//     each occurrence and at each start - a later one, never shown, is refused (WebUI /api/problems/seen);
//   - a problem put right before anyone saw it stays listed ("put right at ...") until "OK, seen";
//   - after "OK, seen" a lasting problem stays listed (seen, off the screen) until put right; the next
//     occurrence starts the count at 1 again, unseen.
// The modules say only what happens: present() / happened() / gone(). The log keeps each occurrence as before
// (the modules' own lines).
namespace Problems {

enum class Kind : uint8_t {
    Feed,        // the update feed not there (OnlineUpdate)
    Install,     // an update from the internet that did not install (OnlineUpdate)
    Mail,        // update emails stopped elsewhere (UpdateMail)
    Name,        // another Wi-Fi network nearby with this clock's name (WiFiManager)
    Save,        // the settings not saved, still trying (Storage)
    Lost,        // settings changes lost at a restart (Storage)
    Unreadable,  // a file the clock could not read, kept aside (FileTools::setAside)
    Texts,       // texts too long in the clock's own files (Storage text notes)
    Calendar,    // the calendar not updated for days: no Wi-Fi / no internet / Hebcal not answering (Calendar)
    Light,       // the light sensor faulty while automatic brightness is on: fixed level held (BrightnessManager)
    Count
};
const char* key(Kind k);                       // "feed", "install", ... - what the page and /api/problems/seen name
bool kindOf(const String& key, Kind& out);

// Read the records kept before a restart - once, after the flash mounts and before anything reports.
void begin();
// Writes waiting changes when the screen stands still (Display goodMomentToWrite) - main loop.
void loop();
// Before a restart (Restart.h writeBeforeRestart): what waits for a still screen, written now
void writeWaiting();
bool writeIsWaiting();   // a change is waiting to be written (/api/status writesWaiting)

// There now, a state (the feed missing, the name shared, a save failing): a new occurrence if it wasn't there,
// or its reason changed; the same again is the same occurrence (a check every day, a retry, a restart).
void present(Kind k, const String& reason);
// An occurrence each call (an install that failed, a file set aside, changes lost at a start). lasting: listed
// after "OK, seen" too, until gone(); not lasting: "OK, seen" ends it.
void happened(Kind k, const String& reason, bool lasting);
// Put right by itself: a record already seen goes; one not seen stays, "put right at", until "OK, seen".
void gone(Kind k);
// The record goes, seen or not: said by another problem now (a save still failing at a restart = changes lost:
// "lost" says it), or put right by the person at the page (a text corrected, the update emails' address confirmed
// again) - they saw it; gone() is for a problem that went by itself, listed until "OK, seen" (the user, 2026-12-06).
// Written at once, like "OK, seen" (a power cut right after must not bring it back).
void forget(Kind k);
// A problem an older version kept in its own file, read at the first start of this one: a record of one
// occurrence, unless one is kept already (never a second count of the same problem).
void carriedOver(Kind k, const String& reason, bool seen, bool lasting);

// Settings' "OK, seen" for the occurrences the page showed: false when `tag` isn't the record's (one happened
// since, or it is gone) - nothing marked.
bool seen(Kind k, uint32_t tag);
// On the screen ("Error - see Settings"): not seen and the module's own rule says so now (`wants`: e.g. the feed
// after 3 days), or put right after it had been on the screen. Asks only - changes nothing (shownOnScreen()).
bool onScreen(Kind k, bool wants);
// The status slide saying "Error - see Settings" went to the screen with k among what it is about (MessageAggregator):
// from now on k stays listed until "OK, seen", even once put right. Only the screen itself calls this, never a preview.
void shownOnScreen(Kind k);
// Listed and not seen (the module's own screen rule aside).
bool unseen(Kind k);
// Listed: not seen yet, or seen and still there.
bool listed(Kind k);
// Its latest reason ("" when not listed) - for a module to tell whether it is still about the same thing.
String reason(Kind k);

// Every record Settings lists, for /api/status "problems".
void toJson(JsonArray out);

// A factory reset: every record gone, and none written again before its restart.
void forgetAll();

}  // namespace Problems
