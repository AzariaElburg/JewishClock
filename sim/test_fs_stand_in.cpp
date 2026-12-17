// =============================================================================
// test_fs_stand_in.cpp - the full simulator's flash stand-in (sim_fs.cpp) against what LittleFS
// promises and the clock's code relies on. Built and run by sim/test_fs_stand_in.py.
//
// Why (2026-12-02): an appended file's position read 0 until its first write (the C library's
// ftell), so on a full flash the log grew past its block anyway; "used" went above "total", the
// clock's free-room count wrapped to a huge number and every room check passed (resilience
// flash_full, once, depending on where the log happened to stand). Here each promise is checked
// directly, every time, in a second.
// =============================================================================
#include <Arduino.h>
#include <LittleFS.h>
#include "sim_platform.h"
#include <cerrno>
#include <cstdio>
#include <filesystem>
#include <string>

namespace stdfs = std::filesystem;
bool Sim::realTiming = false;
void Sim::espDelay(double, double, double, double) {}   // no chip timings here: only what the files do

static int g_failed = 0;
static void check(const char* what, bool ok) {
    printf("%s: %s\n", ok ? "ok   " : "WRONG", what);
    if (!ok) g_failed++;
}

static const size_t BLOCK = 4096;

static void writeFile(const char* path, size_t bytes, const char* mode = "w") {
    File f = LittleFS.open(path, mode, true);
    std::string s(bytes, 'x');
    f.write((const uint8_t*)s.data(), s.size());
    f.close();
}
static size_t freeBlocks() { return (LittleFS.totalBytes() - LittleFS.usedBytes()) / BLOCK; }

// Fills the flash to its last block with one file (as resilience's fill_flash() does from outside).
static void fillToTheLastBlock() {
    size_t free = LittleFS.totalBytes() - LittleFS.usedBytes();
    if (free) writeFile("/filler.bin", free);
}

int main(int argc, char** argv) {
    stdfs::path root = stdfs::path(argc > 1 ? argv[1] : "fs_stand_in_test") / "fs";
    std::error_code ec;
    stdfs::remove_all(root.parent_path(), ec);
    stdfs::create_directories(root, ec);
    Sim::fsRoot = root.string();
    Sim::fsFull = true;   // as jcclock: writes refused when the flash is full

    // ── the mount (LittleFS.begin) and its damaged-flash marker ──
    check("an undamaged flash opens", LittleFS.begin(false));
    writeFile("/keep.txt", 100);
    FILE* m = fopen((root.parent_path() / "mount_fails.txt").string().c_str(), "wb");
    fputs("1\n", m); fclose(m);
    check("damaged once: the first try fails", !LittleFS.begin(false));
    check("... the second opens, nothing lost", LittleFS.begin(false) && LittleFS.exists("/keep.txt"));
    m = fopen((root.parent_path() / "mount_fails.txt").string().c_str(), "wb");
    fputs("99\n", m); fclose(m);
    check("never opening: begin(false) fails", !LittleFS.begin(false));
    check("... begin(true) erases and opens it empty", LittleFS.begin(true) && !LittleFS.exists("/keep.txt"));
    check("... and it opens from then on", LittleFS.begin(false));

    // ── counting as LittleFS counts ──
    size_t used0 = LittleFS.usedBytes();
    writeFile("/small.txt", 512);
    check("a file of up to 512 bytes takes no block (inline)", LittleFS.usedBytes() == used0);
    writeFile("/small.txt", 513);
    check("... one byte more takes a block", LittleFS.usedBytes() == used0 + BLOCK);
    LittleFS.remove("/small.txt");
    check("removed: the block free again", LittleFS.usedBytes() == used0);

    // ── appending starts at the end ──
    writeFile("/log.txt", 10);
    {
        File f = LittleFS.open("/log.txt", "a");
        check("opened to append: its position is its end (10), before any write", f.position() == 10);
        f.write((const uint8_t*)"y", 1);
        f.close();
    }
    check("... the byte went to the end (11 bytes)", LittleFS.open("/log.txt", "r").size() == 11);

    // ── a full flash ──
    writeFile("/log.txt", BLOCK - 100);   // one block, 100 bytes left in it
    LittleFS.mkdir("/log");
    writeFile("/log/l.txt", 10);
    fillToTheLastBlock();
    check("filled: no block free", freeBlocks() == 0);
    {
        File f = LittleFS.open("/log.txt", "a");
        std::string in(50, 'z');
        check("full: an append inside its last block is taken", f.write((const uint8_t*)in.data(), in.size()) == in.size());
        std::string over(200, 'z');
        check("full: an append reaching into a new block is refused", f.write((const uint8_t*)over.data(), over.size()) == 0);
        f.close();
    }
    {   // the same, the file opened afresh to append: the position its end, not 0 (the 2026-12-02 bug)
        File f = LittleFS.open("/log.txt", "a");
        std::string over(200, 'z');
        errno = 0;
        check("full, opened again to append: reaching into a new block is refused", f.write((const uint8_t*)over.data(), over.size()) == 0);
        check("... errno ENOSPC, as LittleFS's file layer sets it", errno == ENOSPC);
        f.close();
    }
    {
        File f = LittleFS.open("/new.json", "w", true);
        std::string big(BLOCK, 'n');
        size_t got = f.write((const uint8_t*)big.data(), big.size());
        f.close();
        check("full: a new file needing a block gets nothing", got == 0);
        LittleFS.remove("/new.json");
    }
    check("full: a new folder (2 blocks of metadata) is refused", !LittleFS.mkdir("/newdir") && !LittleFS.exists("/newdir"));
    {   // an existing file in a folder (made before the flash filled) opens to append - nothing new to allocate
        int opened = 0;
        for (int i = 0; i < 20; i++) { File f = LittleFS.open("/log/l.txt", "a"); opened += (bool)f; f.close(); }
        check("full: a file in a folder opens to append, every time (20 of 20)", opened == 20);
    }
    check("full: 'used' never above 'total'", LittleFS.usedBytes() <= LittleFS.totalBytes());

    // ── rename replaces its target ──
    LittleFS.remove("/filler.bin");
    writeFile("/a.json", 600);
    writeFile("/b.json", 700);
    check("rename over an existing file works", LittleFS.rename("/a.json", "/b.json"));
    check("... the target has the new content, the source is gone",
          LittleFS.open("/b.json", "r").size() == 600 && !LittleFS.exists("/a.json"));
    writeFile("/b.json", 20);
    check("'w' starts the file afresh", LittleFS.open("/b.json", "r").size() == 20);

    // ── a file open in the clock: esp_littlefs answers EBUSY (vfs_littlefs_rename / _unlink, v1.22.3) ──
    writeFile("/c.json", 30);
    {
        File reader = LittleFS.open("/b.json", "r");
        errno = 0;
        check("open: a rename over it is refused", !LittleFS.rename("/c.json", "/b.json"));
        check("... errno EBUSY, as esp_littlefs", errno == EBUSY);
        check("... both files as they were", LittleFS.open("/b.json", "r").size() == 20 && LittleFS.exists("/c.json"));
        check("open: a rename of it is refused", !LittleFS.rename("/b.json", "/d.json"));
        errno = 0;
        check("open: removing it is refused, EBUSY", !LittleFS.remove("/b.json") && errno == EBUSY);
        reader.close();
    }
    check("closed: the rename works", LittleFS.rename("/c.json", "/b.json") && LittleFS.open("/b.json", "r").size() == 30);

    printf("%s\n", g_failed ? "SOME WRONG" : "ALL CORRECT");
    return g_failed ? 1 : 0;
}
