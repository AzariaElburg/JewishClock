#include "ImageLibrary.h"
#include "Texts.h"
#include "StringTools.h"
#include "DiagnosticLog.h"
#include "HealthRecord.h"
#include "Display.h"
#include "Storage.h"
#include "FileTools.h"
#include <LittleFS.h>
#include <vector>
#include <mutex>
#include <algorithm>
#include "Uptime.h"

// === TUNABLES ===
// Kept free on top of what a typical update needs to unpack and what the log
// may still grow (see roomLeft()): a changed icon or two, and the clock's own
// files growing a little (calendar cache, settings).
static const size_t IMAGE_SPACE_MARGIN_BYTES = 160 * 1024;
// The page stores an event's picture first and saves the event after it: until then nothing names the
// picture, and another tab's save removed it as unused (2026-12-11, a code review). Kept this long.
static const int64_t UPLOAD_GRACE_MS = 10LL * 60 * 1000;

namespace {

std::mutex s_uploadedLock;
std::vector<std::pair<String, int64_t>> s_uploaded;   // id, Uptime::ms() stored - under s_uploadedLock

bool inGrace(const String& id) {
    std::lock_guard<std::mutex> g(s_uploadedLock);
    int64_t now = Uptime::ms();
    s_uploaded.erase(std::remove_if(s_uploaded.begin(), s_uploaded.end(),
                     [&](const std::pair<String, int64_t>& u) { return now - u.second >= UPLOAD_GRACE_MS; }), s_uploaded.end());
    for (const auto& u : s_uploaded) if (u.first == id) return true;
    return false;
}
void named(const String& id) {   // an event names it: its grace ends (removed with that event as usual)
    std::lock_guard<std::mutex> g(s_uploadedLock);
    s_uploaded.erase(std::remove_if(s_uploaded.begin(), s_uploaded.end(),
                     [&](const std::pair<String, int64_t>& u) { return u.first == id; }), s_uploaded.end());
}

// What an ordinary update needs room for: it stages only the files that
// changed (Updater.cpp), normally the pages - the web files directly in "/"
// (index.html, update.html, ...); the icons in /IMG rarely change. An
// update that changes much more than that says so when it runs out of room.
size_t typicalUpdateBytes() {
    size_t sum = 0;
    File d = LittleFS.open("/");
    if (!d || !d.isDirectory()) return 0;
    for (File f = d.openNextFile(); f; f = d.openNextFile()) {
        if (!f.isDirectory() && !isClockDataPath(f.path())) sum += f.size();
        f.close();
    }
    d.close();
    return sum;
}

}  // namespace

namespace ImageLibrary {

bool isValidId(const char* id) {
    if (!id || strlen(id) != 8) return false;
    for (const char* p = id; *p; p++) if (!StringTools::asciiHex(*p) || StringTools::asciiUpper(*p)) return false;
    return true;
}

uint32_t crc32(uint32_t crc, const uint8_t* data, size_t len) {
    crc = ~crc;
    for (size_t i = 0; i < len; i++) {
        crc ^= data[i];
        for (int k = 0; k < 8; k++) crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
    }
    return ~crc;
}

String idFromCrc(uint32_t crc) {
    char buf[9];
    snprintf(buf, sizeof(buf), "%08lx", (unsigned long)crc);
    return buf;
}

size_t roomLeft() {
    size_t free = FileTools::freeBytes();
    // The log counted at its full size (DiagnosticLog::MAX_FILE_BYTES): a
    // margin that once covered it stopped doing so when the files grew
    // from 32 to 128 KB (2026-11-07) - pictures could have taken room an
    // update needs.
    // ... and the hourly health record the same (HealthRecord::growthLeft(), 2026-12-21).
    size_t reserve = typicalUpdateBytes() + IMAGE_SPACE_MARGIN_BYTES + DiagnosticLog::growthLeft() + HealthRecord::growthLeft();
    return free > reserve ? free - reserve : 0;
}

bool hasRoomFor(size_t bytes, String* why) {
    size_t left = roomLeft();
    if (left >= bytes) return true;
    if (why) {
        *why = Texts::answerNotEnoughRoomForPictureBeforeSize + String((bytes + 1023) / 1024) + Texts::answerKilobytesSeparatorBeforeFree +
               String(left / 1024) +
               Texts::answerKilobytesLeftKeepingRoomForUpdatesShorterAnimationHint;
    }
    return false;
}

int removeUnused(const EventList& events) {
    // Deleted events keep their pictures while in the recycle bin (restorable).
    EventList deleted;
    bool binRead = Storage::loadEvents(deleted, FS_DELETED_EVENTS_PATH);
    // An events or bin file that could not be read (now kept aside) may use any picture: none is
    // "unused" while one is kept (2026-12-02: an unreadable events.json at the start made the list
    // empty, and every picture was deleted here).
    if (!binRead || Storage::eventsSetAside()) return 0;
    File dir = LittleFS.open(FS_IMAGE_DIR);
    if (!dir || !dir.isDirectory()) return 0;
    std::vector<String> unused;
    for (File f = dir.openNextFile(); f; f = dir.openNextFile()) {
        String name = f.name();   // "<id>.bmp", or a leftover temp file
        f.close();
        String id = name.endsWith(".bmp") ? name.substring(0, name.length() - 4) : "";
        bool used = false;
        for (const auto& ev : events) if (id.length() && (id == ev.image || id == ev.iconImage)) { used = true; break; }
        for (const auto& ev : deleted) if (!used && id.length() && (id == ev.image || id == ev.iconImage)) { used = true; break; }
        if (used) named(id);   // an event has it now: no grace any more
        else if (!(id.length() && inGrace(id))) unused.push_back(String(FS_IMAGE_DIR "/") + name);
    }
    dir.close();
    int removed = 0;
    for (const String& p : unused) {
        if (!FileTools::remove(p)) continue;   // not removed (logged by it): kept, and still shown
        DisplayManager::forgetImage(p.c_str());
        removed++;
    }
    if (removed) DiagnosticLog::record("Images", Texts::logRemovedPicturesNoEventUses, removed);
    return removed;
}

void uploaded(const String& id) {
    std::lock_guard<std::mutex> g(s_uploadedLock);
    for (auto& u : s_uploaded) if (u.first == id) { u.second = Uptime::ms(); return; }
    s_uploaded.push_back({id, Uptime::ms()});
}

}  // namespace ImageLibrary
