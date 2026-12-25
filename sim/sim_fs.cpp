// =============================================================================
// sim_fs.cpp - the flash stand-in: LittleFS on a PC folder (Sim::fsRoot), counted and refused as
// LittleFS counts and refuses (4 KB blocks, inline files, folders' metadata pairs, a full flash),
// with the chip's timings (Sim::espDelay). Moved out of sim_platform.cpp unchanged (2026-12-02) so
// sim/test_fs_stand_in.cpp can check it on its own - the promises the clock's code relies on.
// =============================================================================
#include <Arduino.h>
#include <LittleFS.h>
#include "sim_platform.h"
#include "sim_disk_call.h"
#include <algorithm>
#include <chrono>
#include <cerrno>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <memory>
#include <mutex>
#include <set>
#include <string>
#include <vector>
namespace stdfs = std::filesystem;

std::string simWhoHolds(const std::string& pcPath);                                        // sim_win.cpp
bool simRenameReplace(const std::string& from, const std::string& to, std::string& err);   // sim_win.cpp

LittleFSFS LittleFS;
bool Sim::fsFull = false;   // the full simulator: writes fail when the partition is full, as on the clock

// ── Files: "/path" on the clock = <fsRoot>/path here ──────────────────────────
std::string Sim::fsRoot = "sim_fs";
static std::string pcPath(const char* clockPath) {
    std::string p = clockPath ? clockPath : "/";
    if (p.empty() || p[0] != '/') p = "/" + p;
    return Sim::fsRoot + p;
}

// esp_littlefs's own lock (2026-12-04): on the clock every LittleFS call - open, read, write, close, rename... -
// runs under one mutex per file system, so a write (its flash time included) holds off every other task's file
// work. Until the web server's requests ran beside the main loop here (sim_web.cpp), the simulator's one lock did
// that by accident; now this does it on purpose, as the library.
static std::recursive_mutex& lfsLock() { static std::recursive_mutex m; return m; }
// The main loop's wait for it is marked (sim_disk_call.h): if the holder is inside a disk call the PC holds, that wait is
// the PC's freeze too (the watchdog excuses it, only then). Only a wait that really happens: an owner or a free lock isn't one.
struct LfsLk {
    std::unique_lock<std::recursive_mutex> l;
    LfsLk() : l(lfsLock(), std::defer_lock) {
        if (l.try_lock()) return;
        SimLockWait waiting;
        l.lock();
    }
};
#define LFS_LOCK LfsLk lfsLk_

// The mount (2026-12-02). A damaged flash for tests: "mount_fails.txt" next to the flash folder
// holds how many more tries fail - "1" = one bad try, then it opens (nothing lost); a large number =
// it never opens, so begin(true) erases it (every file of the flash folder gone) and opens it empty,
// as the real library does after a failed mount (the file then goes: the flash is new).
bool LittleFSFS::begin(bool formatOnFail, const char*, uint8_t, const char*) {
    std::error_code ec;
    stdfs::path marker = stdfs::path(Sim::fsRoot).parent_path() / "mount_fails.txt";
    long fails = 0;
    SimDiskCall disk("mount", "flash");   // the whole mount is the PC's disk
    if (FILE* f = fopen(marker.string().c_str(), "rb")) { if (fscanf(f, "%ld", &fails) != 1) fails = 0; fclose(f); }
    if (fails <= 0) return true;
    if (formatOnFail) {
        for (auto& e : stdfs::directory_iterator(Sim::fsRoot, ec)) stdfs::remove_all(e.path(), ec);
        stdfs::remove(marker, ec);
        return true;
    }
    if (FILE* f = fopen(marker.string().c_str(), "wb")) { fprintf(f, "%ld\n", fails - 1); fclose(f); }
    return false;
}

// The clock's open files, by path (2026-12-04): esp_littlefs (v1.22.3, vfs_littlefs_rename / _unlink) refuses a
// rename whose source or target, and a remove whose file, is open in any task - EBUSY, by the path's exact
// text (esp_littlefs_get_fd_by_name). littlefs itself would allow it; the wrapper the clock runs does not.
// Windows refused too, but only by accident of its sharing rules - this is the library's rule, on purpose.
static std::multiset<std::string>& openPaths() { static std::multiset<std::string> s; return s; }
static bool openNow(const char* path) { return openPaths().count(path) > 0; }

namespace fs {
File::File(FILE* fp, const std::string& clockPath, const std::string& pc)
    : fp_(fp, [clockPath](FILE* f) {
          LFS_LOCK;
          if (f) { SimDiskCall disk(true, "fclose", clockPath.c_str()); fclose(f); }
          auto& s = openPaths();
          auto it = s.find(clockPath);
          if (it != s.end()) s.erase(it);
      }), clockPath_(clockPath), pcPath_(pc) {
    LFS_LOCK;
    openPaths().insert(clockPath);
}
File::File(const std::string& clockPath, const std::string& pc) : isDir_(true), clockPath_(clockPath), pcPath_(pc) {
    LFS_LOCK;
    entries_ = std::make_shared<std::vector<std::string>>();
    nextEntry_ = std::make_shared<size_t>(0);
    std::error_code ec;
    {
        SimDiskCall disk(true, "list folder", clockPath.c_str());
        for (auto& e : stdfs::directory_iterator(pc, ec)) entries_->push_back(e.path().filename().string());
    }
    std::sort(entries_->begin(), entries_->end());
}
File::~File() {}
// LittleFS's space, as it counts it (lfs_fs_size() x block size): whole 4 KB
// blocks; a file of up to 512 bytes lives in its folder's own block (inline);
// every folder takes a metadata pair (2 blocks), the file system 2 more.
// Copy-on-write and metadata compaction need a little more than this - the
// clock's boot log ("LittleFS mounted. Free: N bytes") calibrates it.
static const size_t LFS_BLOCK = 4096, LFS_INLINE_MAX = 512;
static size_t lfsBlocksFor(size_t bytes) { return bytes <= LFS_INLINE_MAX ? 0 : (bytes + LFS_BLOCK - 1) / LFS_BLOCK; }
static bool roomFor(const std::string& pcPath, size_t newSize) {
    if (!Sim::fsFull) return true;
    std::error_code ec;
    size_t now = 0;
    { SimDiskCall disk(true, "file size", pcPath.c_str()); now =stdfs::exists(pcPath, ec) ? (size_t)stdfs::file_size(pcPath, ec) : 0; }
    size_t extra = lfsBlocksFor(newSize) > lfsBlocksFor(now) ? (lfsBlocksFor(newSize) - lfsBlocksFor(now)) * LFS_BLOCK : 0;
    return !extra || LittleFS.usedBytes() + extra <= LittleFS.totalBytes();
}
// Folders made on the way to `pcDir` (it and any missing parents), each a metadata pair (2 blocks)
// - refused as a whole when the flash hasn't the room, as LittleFS's mkdir (LFS_ERR_NOSPC). Until
// 2026-12-02 a folder was made on a full flash anyway (sim/test_fs_stand_in.cpp).
static bool makeDirs(const stdfs::path& pcDir) {
    std::error_code ec;
    int missing = 0;
    {
        SimDiskCall disk(true, "folder exists", pcDir.string().c_str());
        for (stdfs::path p = pcDir; !p.empty() && !stdfs::exists(p, ec) && p != stdfs::path(Sim::fsRoot); p = p.parent_path()) missing++;
    }
    if (!missing) return true;
    if (Sim::fsFull && LittleFS.usedBytes() + missing * 2 * LFS_BLOCK > LittleFS.totalBytes()) { errno = ENOSPC; return false; }
    SimDiskCall disk(true, "make folder", pcDir.string().c_str());
    stdfs::create_directories(pcDir, ec);
    return !ec;
}
size_t File::write(uint8_t c) { return write(&c, 1); }
size_t File::write(const uint8_t* buf, size_t n) {
    LFS_LOCK;
    if (!fp_) return 0;
    // Space is looked at only when the write reaches into a new block - the
    // events file is written a character at a time (2000 events timed out
    // when every character walked the whole file system).
    size_t pos = (size_t)ftell(fp_.get());
    if (Sim::fsFull && lfsBlocksFor(pos + n) > lfsBlocksFor(pos)) {
        { SimDiskCall disk(true, "fflush", clockPath_.c_str()); fflush(fp_.get()); }
        if (!roomFor(pcPath_, pos + n)) { errno = ENOSPC; return 0; }   // no room: LFS_ERR_NOSPC -> ENOSPC, as the clock's write returns
    }
    SimDiskCall disk(true, "fwrite", clockPath_.c_str());
    size_t w = fwrite(buf, 1, n, fp_.get());
    written_ += w;
    return w;
}
int File::available() { LFS_LOCK; if (!fp_) return 0; long here = ftell(fp_.get()); return (int)((long)size() - here); }
int File::read() { LFS_LOCK; if (!fp_) return -1; SimDiskCall disk(true, "fgetc", clockPath_.c_str()); int c = fgetc(fp_.get()); return c == EOF ? -1 : c; }
int File::peek() { LFS_LOCK; if (!fp_) return -1; SimDiskCall disk(true, "fgetc", clockPath_.c_str()); int c = fgetc(fp_.get()); if (c != EOF) ungetc(c, fp_.get()); return c == EOF ? -1 : c; }
size_t File::read(uint8_t* buf, size_t n) { LFS_LOCK; if (!fp_) return 0; SimDiskCall disk(true, "fread", clockPath_.c_str()); return fread(buf, 1, n, fp_.get()); }
bool File::seek(uint32_t pos) { LFS_LOCK; if (!fp_) return false; SimDiskCall disk(true, "fseek", clockPath_.c_str()); return fseek(fp_.get(), (long)pos, SEEK_SET) == 0; }
size_t File::position() const { return fp_ ? (size_t)ftell(fp_.get()) : 0; }
size_t File::size() const {
    LFS_LOCK;
    if (!fp_) return 0;
    SimDiskCall disk(true, "fflush + file size", clockPath_.c_str());
    fflush(fp_.get());
    std::error_code ec; auto s = stdfs::file_size(pcPath_, ec);
    return ec ? 0 : (size_t)s;
}
// The ESP32's flash (measured on the clock): a log line's write with open/close up to 287 ms, the calendar
// cache ~155 ms, opening 28 picture files 0.9 s. Sim::espDelay draws around these. A close costs by the
// bytes written since the open - not by the file's size: an append (the log, "a") writes only its new
// bytes (littlefs copies at most the last block). Charged by the size, every log line cost ~440 ms once
// the log was ~70 KB - a "SLOW STEP" line each, written again slowly: a flood that rotated the log every
// few minutes (2026-11-30, resilience ntp).
static const double FLASH_CLOSE_BASE_MS = 20, FLASH_MS_PER_KB = 6, FLASH_CLOSE_CEILING_MS = 400;
static const double FLASH_OPEN_MS = 8, FLASH_OPEN_CEILING_MS = 60, FLASH_META_MS = 15, FLASH_META_CEILING_MS = 150;
void File::close() {
    LFS_LOCK;
    if (fp_ && !isDir_ && written_) Sim::espDelay(FLASH_CLOSE_BASE_MS + FLASH_MS_PER_KB * written_ / 1024.0, FLASH_CLOSE_CEILING_MS);
    fp_.reset(); isDir_ = false; written_ = 0;
}
time_t File::getLastWrite() {
    LFS_LOCK;   // as every call of esp_littlefs (the mark of a held disk call is one at a time)
    std::error_code ec;
    SimDiskCall disk(true, "last write time", clockPath_.c_str());
    auto t = stdfs::last_write_time(pcPath_, ec);
    if (ec) return 0;
    // file_time_type's clock to seconds since 1970 (C++17: no clock_cast yet).
    auto sys = std::chrono::time_point_cast<std::chrono::system_clock::duration>(
        t - stdfs::file_time_type::clock::now() + std::chrono::system_clock::now());
    return (time_t)std::chrono::duration_cast<std::chrono::seconds>(sys.time_since_epoch()).count();
}
void File::flush() { LFS_LOCK; if (fp_) { SimDiskCall disk(true, "fflush", clockPath_.c_str()); fflush(fp_.get()); } }
const char* File::name() const {
    size_t slash = clockPath_.find_last_of('/');
    return slash == std::string::npos ? clockPath_.c_str() : clockPath_.c_str() + slash + 1;
}
File File::openNextFile(const char* mode) {
    if (!isDir_ || !entries_ || *nextEntry_ >= entries_->size()) return File();
    std::string child = clockPath_ + (clockPath_.size() > 1 ? "/" : "") + (*entries_)[(*nextEntry_)++];
    return LittleFS.open(child.c_str(), mode);
}

File FS::open(const char* path, const char* mode, bool create) {
    LFS_LOCK;
    Sim::espDelay(FLASH_OPEN_MS, FLASH_OPEN_CEILING_MS);   // LittleFS finds the file: its directory blocks read
    std::string pc = pcPath(path);
    std::error_code ec;
    bool isDir;
    { SimDiskCall disk(true, "is folder", path); isDir =stdfs::is_directory(pc, ec); }
    if (isDir) return File(path, pc);
    bool writing = mode && (mode[0] == 'w' || mode[0] == 'a');
    if (writing && !makeDirs(stdfs::path(pc).parent_path())) return File();   // its folder: no room for it
    std::string m = std::string(mode ? mode : "r") + "b";
    FILE* fp;
    { SimDiskCall disk(true, "fopen", path); fp = fopen(pc.c_str(), m.c_str()); }
    if (!fp) {   // a file there that won't open: who holds it (a missing one read is normal - not said)
        int e = errno;
        SimDiskCall disk(true, "open failed: who holds", path);
        if (writing || stdfs::exists(pc, ec))
            fprintf(stderr, "[sim] FS open %s \"%s\" FAILED (errno %d: %s); held by: %s\n", path, m.c_str(), e, strerror(e), simWhoHolds(pc).c_str());
        errno = e;
        return File();
    }
    // Appending starts at the end, as LittleFS's position does. The C library's ftell() says 0 until
    // the first write (checked 2026-12-02 with a test program): write() then never saw an appended
    // file reach into a new block, a full flash took the log's growth anyway, and the clock's count
    // of free room went below zero (resilience flash_full: every save let through its room check).
    if (mode && mode[0] == 'a') { SimDiskCall disk(true, "fseek", path); fseek(fp, 0, SEEK_END); }
    return File(fp, path, pc);
}
bool FS::exists(const char* path) { LFS_LOCK; SimDiskCall disk(true, "exists", path); std::error_code ec; return stdfs::exists(pcPath(path), ec); }
bool FS::remove(const char* path) {
    LFS_LOCK;
    Sim::espDelay(FLASH_META_MS, FLASH_META_CEILING_MS);
    if (openNow(path)) { errno = EBUSY; return false; }   // as esp_littlefs (openPaths())
    std::error_code ec;
    SimDiskCall disk(true, "remove", path);
    bool ok = stdfs::remove(pcPath(path), ec);
    if (ec && stdfs::exists(pcPath(path)))   // there, but not removable: who holds it (see FS::rename)
        fprintf(stderr, "[sim] FS remove %s FAILED (%d: %s); held by: %s\n", path, ec.value(), ec.message().c_str(),
                simWhoHolds(pcPath(path)).c_str());
    return ok;
}
bool FS::rename(const char* from, const char* to) {
    LFS_LOCK;
    Sim::espDelay(FLASH_META_MS, FLASH_META_CEILING_MS);
    // One try, as the flash: a closed file's rename doesn't fail by itself there. What made it
    // fail here (2026-11-14/15) was the simulator's own curl holding the clock's open files -
    // fixed at its start (sim_win.cpp simRun()); retries had only hidden it. A failure says
    // who holds the file.
    // As LittleFS: a rename replaces the target whoever reads it (2026-12-01: a test reading the calendar file
    // made the clock's save fail - "Permission denied", the old calendar kept). POSIX-style replace
    // (sim_win.cpp simRenameReplace); readers that open with delete-sharing (sim/clock_facts.py
    // read_clock_bytes) never block it. The clock's OWN open files do, as esp_littlefs (openPaths()).
    if (openNow(from) || openNow(to)) { errno = EBUSY; return false; }
    std::string err;
    SimDiskCall disk(true, "rename", from);
    bool ok = simRenameReplace(pcPath(from), pcPath(to), err);
    std::error_code ec;
    if (!ok && stdfs::exists(pcPath(from), ec))
        fprintf(stderr, "[sim] FS rename %s -> %s FAILED (%s); held by: %s\n", from, to, err.c_str(),
                simWhoHolds(pcPath(from)).c_str());
    return ok;
}
bool FS::mkdir(const char* path) { LFS_LOCK; return makeDirs(pcPath(path)); }
bool FS::rmdir(const char* path) { LFS_LOCK; SimDiskCall disk(true, "remove folder", path); std::error_code ec; return stdfs::remove(pcPath(path), ec); }
size_t FS::usedBytes() {
    LFS_LOCK;
    SimDiskCall disk(true, "walk all files", "");
    size_t blocks = 2 + 2;   // superblock pair + the root folder's pair
    std::error_code ec;
    for (auto& e : stdfs::recursive_directory_iterator(Sim::fsRoot, ec)) {
        if (e.is_directory(ec)) blocks += 2;
        else if (e.is_regular_file(ec)) blocks += lfsBlocksFor((size_t)e.file_size(ec));
    }
    return blocks * LFS_BLOCK;
}
} // namespace fs
