#pragma once
#include "FS.h"

class LittleFSFS : public fs::FS {
public:
    // Like the library's: false when the flash can't be opened; formatOnFail = erased and opened empty.
    // A damaged flash for tests (sim_platform.cpp): mount_fails.txt next to the flash folder.
    bool begin(bool formatOnFail = false, const char* basePath = "/littlefs", uint8_t maxOpenFiles = 10, const char* label = nullptr);
    void end() {}
};
extern LittleFSFS LittleFS;
