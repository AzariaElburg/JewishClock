#include "Config.h"
#include "FileTools.h"
#include <Arduino.h>
#include <LittleFS.h>
#include "StringTools.h"
#include "DiagnosticLog.h"
#include "Problems.h"
#include "Texts.h"
#include "Uptime.h"
#include <algorithm>
#include <cerrno>
#include <functional>
#include <mutex>

// === TUNABLES ===
// Copies of one unreadable file kept in FS_UNREADABLE_DIR (setAside()); past that (unreadable at
// nine starts in a row, nobody looking) the next is not moved - and so not written over either.
static const int SET_ASIDE_MAX_COPIES = 9;
// A rename / remove refused because the file is open in another task (EBUSY - see whenFree()): tried
// again every BUSY_RETRY_MS, for at most BUSY_WAIT_MAX_MS. Readers keep a file open for one read
// (a settings file: a few ms; the log streamed to a browser: longer - that one is waited for no longer).
static const int64_t BUSY_RETRY_MS = 10;
static const int64_t BUSY_WAIT_MAX_MS = 1000;
static const int64_t BUSY_LOG_GAP_MS = 60 * 1000;   // "waited" lines: at most one a minute (+N like it)

namespace FileTools {

// esp_littlefs refuses a rename whose source or target - and a remove whose file - is open in any task:
// EBUSY (its vfs_littlefs_rename / _unlink, v1.22.3; littlefs itself would allow it). The web server's task
// and the main loop read and write the same files side by side (2026-12-04, found once the simulator ran
// them so: the failed update's notice could not count its days while /api/status was reading that file).
// So a busy file is waited for, briefly; every other refusal is answered at once.
static bool whenFree(const char* what, const char* path, const std::function<bool()>& act) {
    errno = 0;
    if (act()) return true;
    if (errno != EBUSY) return false;
    int64_t start = Uptime::ms(), waited = 0;
    bool ok = false;
    while (!ok && errno == EBUSY && waited < BUSY_WAIT_MAX_MS) {
        delay(BUSY_RETRY_MS);
        errno = 0;
        ok = act();
        waited = Uptime::ms() - start;
    }
    int err = errno;
    if (ok) DiagnosticLog::recordLimited("fs-busy", BUSY_LOG_GAP_MS, "FS", Texts::logFileOpenInAnotherTaskWaited, what, path, (long long)waited);
    else    DiagnosticLog::recordLimited("fs-busy-failed", BUSY_LOG_GAP_MS, "FS", Texts::logFileRefusedAfterWaiting, what, path,
                                         (long long)waited, err, err == EBUSY ? Texts::logStillOpenInAnotherTask : "");
    errno = err;
    return ok;
}

bool rename(const char* from, const char* to) {
    return whenFree(Texts::logRenameTo, to, [&] { return LittleFS.rename(from, to); });
}
bool remove(const char* path) {
    return whenFree("remove", path, [&] { return LittleFS.remove(path); });
}
bool removeIfUnused(const char* path) {
    if (!LittleFS.exists(path)) return true;
    errno = 0;
    if (LittleFS.remove(path)) return true;
    if (errno != EBUSY)
        DiagnosticLog::recordLimited("fs-remove-unused", BUSY_LOG_GAP_MS, "FS", Texts::logFileCouldNotBeRemovedFlashFree,
                                     path, errno, (unsigned)freeBytes());
    return false;
}

size_t freeBytes() {
    size_t total = LittleFS.totalBytes(), used = LittleFS.usedBytes();
    return total > used ? total - used : 0;
}
static String freeKb() { return String((unsigned)(freeBytes() / 1024)); }

bool removeOrSay(const char* path, const char* what) {
    if (!LittleFS.exists(path)) return true;
    if (remove(path)) return true;
    DiagnosticLog::record("FS", Texts::logFileWithPurposeCouldNotBeRemovedFlashFree, path, what, errno, (unsigned)freeBytes());
    return false;
}

bool readWhole(const char* path, String& out, String* why) {
    out = String();
    File f = LittleFS.open(path, "r");
    if (!f || f.isDirectory()) {
        if (f) f.close();
        if (why) *why = Texts::fill(Texts::answerReadCouldNotOpenFile, path);
        return false;
    }
    size_t size = f.size();
    if (!out.reserve(size)) {
        f.close();
        if (why) *why = Texts::fill(Texts::answerReadNoMemoryForWholeFile, path, String((unsigned)size));
        return false;
    }
    char buf[512];   // into the room reserved above - readString() would build a second copy first
    size_t n;
    bool grew = true;
    while (grew && out.length() < size && (n = f.read((uint8_t*)buf, sizeof buf)) > 0) grew = out.concat(buf, n);
    f.close();
    if (out.length() != size) {
        if (why) *why = Texts::fill(Texts::answerReadOnlyPartOfFile, { String((unsigned)out.length()), String((unsigned)size), path });
        out = String();
        return false;
    }
    return true;
}

// Paths of unreadable files that could not be moved aside (setAside()): never written over.
// Read and written from the web task and the main loop -> a lock.
static std::mutex s_blockedLock;
static std::vector<String> s_blocked;
static bool blocked(const char* path) {
    std::lock_guard<std::mutex> g(s_blockedLock);
    for (const String& p : s_blocked) if (p.equalsIgnoreCase(path)) return true;
    return false;
}

// One failure: the reason to the caller and one log line (the same words).
static bool failed(const char* path, const String& reason, String* why) {
    DiagnosticLog::record("Storage", Texts::logSaveFailedPreviousFileKept, path, reason.c_str());
    if (why) *why = reason;
    return false;
}

// The checks both writers share: the temp file holds exactly `want` bytes, then it replaces the
// file (LittleFS's rename replaces the target in one step).
static bool finish(const char* path, const String& tmp, size_t want, size_t written, String* why) {
    size_t onFile = 0;
    File check = LittleFS.open(tmp, "r");
    if (check) { onFile = check.size(); check.close(); }
    if (!want || written != want || onFile != want) {
        remove(tmp.c_str());
        if (!want) return failed(path, Texts::fill(Texts::answerSaveCameOutEmpty, path), why);
        size_t got = written < onFile ? written : onFile;
        return failed(path, Texts::fill(Texts::answerSaveOnlyPartReachedStorage, { String((unsigned)got), String((unsigned)want), path, freeKb() }), why);
    }
    if (!rename(tmp.c_str(), path)) {
        remove(tmp.c_str());
        return failed(path, Texts::fill(Texts::answerSaveCouldNotReplaceOldCopy, path), why);
    }
    return true;
}

// Opens the temp file for a save, or says why not.
static bool openTemp(const char* path, const String& tmp, File& f, String* why) {
    if (blocked(path)) return failed(path, Texts::fill(Texts::answerSaveBlockedFileUnreadable, path), why);
    f = LittleFS.open(tmp, "w", true);
    if (!f) return failed(path, Texts::fill(Texts::answerSaveCouldNotStartNewCopy, path, freeKb()), why);
    return true;
}

// The JSON writer hands its output over a character at a time. Into the file in 512-byte pieces,
// and not another byte once the flash refuses one (2026-11-18, resilience flash_full): straight
// into the file, every character after a refused one was tried again - each try a search for a
// free block - and a refused events save took 15-20 s while holding EventsLock; the main loop
// waited on it and the task watchdog restarted the clock.
class PieceWriter : public Print {
public:
    explicit PieceWriter(File& f) : f_(f) {}
    size_t write(uint8_t c) override { return write(&c, 1); }
    size_t write(const uint8_t* p, size_t n) override {
        if (failed_) return 0;
        size_t taken = 0;
        while (n) {
            size_t k = n < sizeof(buf_) - len_ ? n : sizeof(buf_) - len_;
            memcpy(buf_ + len_, p, k);
            len_ += k; p += k; n -= k; taken += k;
            if (len_ == sizeof(buf_) && !push()) return 0;
        }
        return taken;
    }
    bool push() {   // the piece into the file; false once the file has refused
        if (failed_ || !len_) return !failed_;
        size_t k = f_.write(buf_, len_);
        written_ += k;
        failed_ = k != len_;
        len_ = 0;
        return !failed_;
    }
    size_t written() const { return written_; }
private:
    File& f_;
    uint8_t buf_[512];
    size_t len_ = 0, written_ = 0;
    bool failed_ = false;
};

// One save of a file at a time (2026-12-04, found by the simulator running web requests beside the main
// loop): two saves of /config.json at once - a page request and the main loop's - shared /config.json.tmp;
// one emptied it while the other wrote it, and both failed ("could not put the new copy in place", "only 0
// of 2630 bytes"). Each path has its own lock (saves of different files don't wait for each other); a wait
// over WRITE_WAIT_NOTE_MS is logged. Never taken around anything that takes another lock.
static const int64_t WRITE_WAIT_NOTE_MS = 500;
static std::mutex s_writeLocksGuard;
static std::vector<std::pair<String, std::mutex*>> s_writeLocks;   // the paths saved whole: a handful, never removed
static std::mutex& writeLockFor(const char* path) {
    std::lock_guard<std::mutex> g(s_writeLocksGuard);
    for (auto& p : s_writeLocks) if (p.first == path) return *p.second;
    s_writeLocks.emplace_back(String(path), new std::mutex());
    return *s_writeLocks.back().second;
}
class WriteTurn {
public:
    explicit WriteTurn(const char* path) : lk_(writeLockFor(path), std::defer_lock) {
        int64_t t0 = Uptime::ms();
        lk_.lock();
        int64_t waited = Uptime::ms() - t0;
        if (waited > WRITE_WAIT_NOTE_MS)
            DiagnosticLog::recordLimited("fs-write-turn", 60 * 1000, "FS", Texts::logSaveWaitedForAnotherSaveOfSameFile, path, (long long)waited);
    }
private:
    std::unique_lock<std::mutex> lk_;
};

bool writeJsonAtomic(const char* path, const JsonDocument& doc, String* why) {
    WriteTurn turn(path);
    // A document that lost members to a failed allocation measures and writes "whole" - only it knows
    // (2026-12-11, a code review: a big events list could be saved without some events, answered "Saved")
    if (doc.overflowed()) return failed(path, Texts::fill(Texts::answerSaveRanOutOfMemoryPuttingTogether, path), why);
    String tmp = String(path) + ".tmp";
    size_t want = measureJson(doc);
    File f;
    if (!openTemp(path, tmp, f, why)) return false;
    PieceWriter out(f);
    serializeJson(doc, out);
    out.push();
    f.close();
    return finish(path, tmp, want, out.written(), why);   // what reached the file, not what the writer was handed
}

bool writeTextAtomic(const char* path, const String& text, String* why) {
    WriteTurn turn(path);
    String tmp = String(path) + ".tmp";
    File f;
    if (!openTemp(path, tmp, f, why)) return false;
    size_t written = f.write((const uint8_t*)text.c_str(), text.length());
    f.close();
    return finish(path, tmp, text.length(), written, why);
}

// "/events.json", n -> "/unreadable/events.json" (n = 1) or "/unreadable/events-<n>.json"
static String asidePath(const char* path, int n) {
    String name = path;
    int slash = name.lastIndexOf('/');
    if (slash >= 0) name = name.substring(slash + 1);
    if (n > 1) {
        int dot = name.lastIndexOf('.');
        String num = "-" + String(n);
        name = dot > 0 ? name.substring(0, dot) + num + name.substring(dot) : name + num;
    }
    return String(FS_UNREADABLE_DIR "/") + name;
}

// The files in FS_UNREADABLE_DIR, read from flash once (the status slide asks every round - the
// main loop must not wait on the flash for it), then kept up to date by setAside(). Under s_blockedLock.
static std::vector<String> s_aside;
static bool s_asideRead = false;

String setAside(const char* path, const char* reason) {
    if (!LittleFS.exists(FS_UNREADABLE_DIR)) LittleFS.mkdir(FS_UNREADABLE_DIR);
    for (int n = 1; n <= SET_ASIDE_MAX_COPIES; n++) {
        String to = asidePath(path, n);
        if (LittleFS.exists(to)) continue;
        if (rename(path, to.c_str())) {
            DiagnosticLog::record("Storage", Texts::logFileUnreadableMovedAside, path, reason, to.c_str());
            {
                std::lock_guard<std::mutex> g(s_blockedLock);
                if (s_asideRead) s_aside.push_back(to);
            }
            // Settings (Problems.h "unreadable"): each file one occurrence, named - kept there as long as it is kept
            String name = path;
            name = name.substring(name.lastIndexOf('/') + 1);
            Problems::happened(Problems::Kind::Unreadable, Texts::fill(Texts::answerFileUnreadableAtStartKeptAside, name, to), true);
            return to;
        }
        break;
    }
    {
        std::lock_guard<std::mutex> g(s_blockedLock);
        s_blocked.push_back(path);
    }
    DiagnosticLog::record("Storage", Texts::logFileUnreadableCouldNotBeMovedAside, path, reason);
    return "";
}

std::vector<String> setAsideFiles() {
    std::lock_guard<std::mutex> g(s_blockedLock);
    if (!s_asideRead) {
        s_asideRead = true;
        File d = LittleFS.open(FS_UNREADABLE_DIR);
        if (d && d.isDirectory()) {
            for (File f = d.openNextFile(); f; f = d.openNextFile()) {
                if (!f.isDirectory()) s_aside.push_back(f.path());
                f.close();
            }
        }
        if (d) d.close();
    }
    std::vector<String> out = s_aside;
    std::sort(out.begin(), out.end(), [](const String& a, const String& b) { return a < b; });
    return out;
}

void skipUtf8ByteOrderMark(fs::File &f) {
    if (!f || f.isDirectory()) return;

    // Look at the first byte without advancing the internal file pointer
    if (f.peek() == 0xEF) {
        uint8_t bom[3];
        // Try to read the 3-byte sequence
        if (f.read(bom, 3) == 3 && bom[0] == 0xEF && bom[1] == 0xBB && bom[2] == 0xBF) {
            // The sequence matches the UTF-8 Byte Order Mark; the pointer is now at byte 4.
        } else {
            // It was not a Byte Order Mark; reset the file pointer back to the very beginning.
            f.seek(0);
        }
    }
}

void listDirRecursive(const char * path, const String& indent) {
    File root = LittleFS.open(path);
    if(!root || !root.isDirectory()){
        CLOCK_LOGF("FS_List", Texts::logFailedToOpenDirectory, indent.c_str(), path);
        return;
    }

    File file = root.openNextFile();
    if (!file && strcmp(path, "/") == 0) { // Only show empty message for root
        CLOCK_LOGF("FS_List", Texts::logFilesystemIsEmpty);
    }

    while(file){
        // path(), not name(): name() is only the file's own name ("Torah.bmp"),
        // which listed folder contents as if they were in the root.
        String pathName = file.path();

        if(file.isDirectory()){
            CLOCK_LOGF("FS_List", Texts::logFilesystemListingDirectory, indent.c_str(), pathName.c_str());
            listDirRecursive(pathName.c_str(), indent + "  ");
        } else {
            CLOCK_LOGF("FS_List", Texts::logFilesystemListingFile, indent.c_str(), pathName.c_str(), (unsigned)file.size());
        }
        file = root.openNextFile();   // the next entry of the FOLDER (file.openNextFile() stopped the listing early)
    }
}

} // namespace FileTools