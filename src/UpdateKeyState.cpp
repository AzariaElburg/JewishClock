// UpdateKeyState - see include/UpdateKeyState.h.
#include "UpdateKeyState.h"
#include "Texts.h"
#include "UpdateKey.h"
#include "UpdateSignature.h"
#include "Version.h"
#include "Updater.h"
#include "StringTools.h"
#include "DiagnosticLog.h"
#include "SettingsLock.h"

#include <mutex>

namespace {
// The key in use - replaced by "Paste a key" (web task) while an upload may copy it (2026-12-11, a code
// review: filled in place, a copy then could get no key or half of one). Under s_keyLock.
std::mutex s_keyLock;
uint8_t s_der[128];
size_t  s_len = 0;

String hexOf(const uint8_t* p, size_t n) {
    static const char H[] = "0123456789abcdef";
    String s;
    for (size_t i = 0; i < n; i++) { s += H[p[i] >> 4]; s += H[p[i] & 15]; }
    return s;
}
String idOf(const uint8_t* p, size_t n) {
    UpdateSignature::Sha256 sha;
    sha.add(p, n);
    uint8_t h[32];
    sha.finish(h);
    return hexOf(h, 8);   // as utils/update_key.py key_id()
}
}  // namespace

namespace UpdateKeyState {

bool parseHex(const char* hex, uint8_t* out, size_t cap, size_t& len) {
    len = 0;
    if (!hex) return false;
    int hi = -1;
    for (const char* c = hex; *c; c++) {
        int v = (*c >= '0' && *c <= '9') ? *c - '0' : (*c >= 'a' && *c <= 'f') ? *c - 'a' + 10 : (*c >= 'A' && *c <= 'F') ? *c - 'A' + 10 : -1;
        if (v < 0) { if (*c == ' ' || *c == '\n' || *c == '\r' || *c == ',' || *c == ':') continue; return false; }
        if (hi < 0) { hi = v; continue; }
        if (len >= cap) return false;
        out[len++] = (uint8_t)(hi << 4 | v);
        hi = -1;
    }
    // A P-256 public key in DER: SEQUENCE ... ending in 04 || X || Y
    return hi < 0 && len >= 65 && out[0] == 0x30 && out[len - 65] == 0x04;
}

bool adopt(AppConfig& cfg) {
    uint8_t tmp[128];
    size_t n = 0;
    bool usable = parseHex(cfg.updateKey, tmp, sizeof(tmp), n) && n > 0;   // none, or not a key (a hand-edited file): the firmware's own
    if (usable && strcmp(cfg.updateKeyBy, FIRMWARE_VERSION) == 0 && !Updater::justInstalled()) { use(cfg.updateKey); return false; }
    // One there that isn't a key: said before it is replaced (2026-12-02: replaced silently)
    if (cfg.updateKey[0] && !usable)
        DiagnosticLog::record("OTA", Texts::logSavedUpdateKeyNotAKeyReplacedByFirmwaresOwn,
                              (unsigned)strlen(cfg.updateKey), cfg.updateKeyBy[0] ? cfg.updateKeyBy : "-");
    String hex = hexOf(UPDATE_PUBLIC_KEY_DER, sizeof(UPDATE_PUBLIC_KEY_DER));
    {
        SettingsLock::Guard g;
        StringTools::utf8Copy(cfg.updateKey, hex.c_str());
        StringTools::utf8Copy(cfg.updateKeyBy, FIRMWARE_VERSION);
    }
    use(hex.c_str());
    DiagnosticLog::record("OTA", Texts::logUpdateKeySetByVersion, id().c_str(), FIRMWARE_VERSION);
    return true;
}

void use(const char* hex) {
    uint8_t d[sizeof(s_der)];
    size_t n = 0;
    bool ok = parseHex(hex, d, sizeof(d), n);
    {
        std::lock_guard<std::mutex> g(s_keyLock);
        if (ok) memcpy(s_der, d, n);
        s_len = ok ? n : 0;   // no key: every update is refused - said (2026-12-02)
    }
    if (!ok && hex && hex[0]) DiagnosticLog::record("OTA", Texts::logUpdateKeyNotUsableUpdatesRefusedUntilPasted, (unsigned)strlen(hex));
}

bool has() { std::lock_guard<std::mutex> g(s_keyLock); return s_len > 0; }

size_t copyDer(uint8_t* out, size_t cap) {
    std::lock_guard<std::mutex> g(s_keyLock);
    if (s_len > cap) return 0;
    memcpy(out, s_der, s_len);
    return s_len;
}

String id() {
    uint8_t d[sizeof(s_der)];
    size_t n = copyDer(d, sizeof(d));
    return n ? idOf(d, n) : String();
}

String canonical(const char* hex) {
    uint8_t d[128];
    size_t n;
    return parseHex(hex, d, sizeof(d), n) ? hexOf(d, n) : String();
}

String idOfHex(const char* hex) {
    uint8_t d[128];
    size_t n;
    return parseHex(hex, d, sizeof(d), n) ? idOf(d, n) : String();
}

}  // namespace UpdateKeyState
