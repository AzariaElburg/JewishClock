#pragma once
#include <Arduino.h>
#include <FS.h>
#include <ArduinoJson.h>
#include <vector>

namespace FileTools {
    void skipUtf8ByteOrderMark(fs::File &f);
    void listDirRecursive(const char * path, const String& indent);

    // Whole files or none (2026-11-18): written to <path>.tmp and renamed over <path> only when
    // every byte is in it. A full flash takes part of a write and says so only in the count it
    // returns - the events save compared the file with that count, so a cut-off events.json passed,
    // replaced the good one, and every event was gone at the next start (found by the flash_full
    // drill). False = not saved, the old file untouched, the reason logged. Every file the clock
    // writes whole goes through these.
    // why (2026-12-02, the user: the reason as detected, never a guessed "storage full"): what went
    // wrong, in words for the page (Texts::answerSaveCouldNotStartNewCopy / saveShort / saveEmpty / saveCantReplace /
    // saveBlocked) - the caller hands it on, e.g. Texts::answerNotSavedBecause / saveLater.
    bool writeJsonAtomic(const char* path, const JsonDocument& doc, String* why = nullptr);
    bool writeTextAtomic(const char* path, const String& text, String* why = nullptr);

    // A file the clock could not read is never written over or acted on (2026-12-02: an unreadable
    // events.json was replaced by the next save, an unreadable recycle bin likewise, and an empty
    // list from either let the picture clean-up delete every picture). setAside() moves it into
    // FS_UNREADABLE_DIR (events.json -> /unreadable/events.json, then events-2.json ... -9) and logs
    // it; the new place, or "" if it could not be moved - then that path is refused by the writers
    // above until a restart (saveBlocked), so it is still never written over.
    String setAside(const char* path, const char* reason);
    // The files kept there (their full paths), by name. Read from flash at the first call only
    // (main.cpp's start), kept in memory after that.
    std::vector<String> setAsideFiles();
    // A whole file into `out`, or false with the reason (2026-12-11, a code review: the backup read its files
    // unchecked - a failed open gave invalid JSON, a String that couldn't grow a cut-off events list, and both
    // were stored as whole). Checks: opened, room in memory for all of it, every byte read.
    bool readWhole(const char* path, String& out, String* why = nullptr);
    // Free room on the flash, in bytes.
    size_t freeBytes();
    // A file removed - none there is fine; one that stays is logged with errno and what it was for
    // (2026-12-02: a mail queue file that couldn't be removed would send its mail again and again).
    // False: it is still there.
    bool removeOrSay(const char* path, const char* what);
    // Every rename and remove of the clock's files (scripts/check_rules.py: no LittleFS.rename/remove
    // elsewhere). esp_littlefs refuses either while the file is open in another task (EBUSY) - the web
    // server's task and the main loop use the same files at once: waited for briefly, logged (FileTools.cpp).
    // False = not done, errno says why.
    bool rename(const char* from, const char* to);
    bool remove(const char* path);
    inline bool rename(const String& from, const String& to) { return rename(from.c_str(), to.c_str()); }
    inline bool remove(const String& path) { return remove(path.c_str()); }
    // Removed only if no task has it open now - nothing waited for (a leftover answer file: one still being
    // sent stays for next time). true = removed or not there; any other failure than "open" is logged.
    bool removeIfUnused(const char* path);
}