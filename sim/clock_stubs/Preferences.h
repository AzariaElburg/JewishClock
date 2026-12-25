// Stand-in for Arduino-ESP32's Preferences (the chip's NVS - its own flash area, apart from LittleFS):
// one file per namespace under the simulated clock's state folder (<state>/nvs_<namespace>.txt), like the
// chip's - kept by restarts, power cuts, updates, uploadfs and a factory reset (which empties LittleFS
// only); lost only when that folder goes (a full erase). Strings only - all the firmware stores there.
#pragma once
#include <Arduino.h>
#include "sim_disk_call.h"
#include <fstream>
#include <map>
#include <string>

namespace Sim { extern std::string stateDir; }

class Preferences {
public:
    bool begin(const char* name, bool readOnly = false) {
        path_ = Sim::stateDir + "/nvs_" + name + ".txt";
        ro_ = readOnly;
        kv_.clear();
        std::ifstream f(path_, std::ios::binary);
        std::string line;
        while (std::getline(f, line)) {
            size_t eq = line.find('=');
            if (eq != std::string::npos) kv_[line.substr(0, eq)] = unescape(line.substr(eq + 1));
        }
        open_ = true;
        return true;
    }
    void end() { open_ = false; }
    bool isKey(const char* key) { return open_ && kv_.count(key); }
    String getString(const char* key, const String& def = String()) {
        auto it = kv_.find(key);
        return open_ && it != kv_.end() ? String(it->second.c_str()) : def;
    }
    size_t putString(const char* key, const String& value) {
        if (!open_ || ro_) return 0;
        kv_[key] = value.c_str();
        return save() ? value.length() : 0;
    }
    bool remove(const char* key) {
        if (!open_ || ro_ || !kv_.count(key)) return false;   // as the chip's: false for a key not there
        kv_.erase(key);
        return save();
    }

private:
    // A value may hold any text, line breaks too (the chip's NVS keeps it as given): escaped in this file's lines.
    static std::string escape(const std::string& s) {
        std::string o;
        for (char c : s) { if (c == '\\') o += "\\\\"; else if (c == '\n') o += "\\n"; else if (c == '\r') o += "\\r"; else o += c; }
        return o;
    }
    static std::string unescape(const std::string& s) {
        std::string o;
        for (size_t i = 0; i < s.size(); i++) {
            if (s[i] != '\\' || i + 1 == s.size()) { o += s[i]; continue; }
            char n = s[++i];
            o += n == 'n' ? '\n' : n == 'r' ? '\r' : n;
        }
        return o;
    }
    bool save() {
        SimDiskCall disk("write preferences", path_.c_str());   // the PC's disk (sim_disk_call.h)
        std::ofstream f(path_, std::ios::binary | std::ios::trunc);
        for (auto& p : kv_) f << p.first << '=' << escape(p.second) << '\n';
        return (bool)f;
    }
    std::string path_;
    std::map<std::string, std::string> kv_;
    bool open_ = false, ro_ = false;
};
