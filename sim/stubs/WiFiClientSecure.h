#pragma once
#include <Arduino.h>

class WiFiClient {
public:
    virtual ~WiFiClient() {}
    virtual const char* simCaPem() const { return nullptr; }   // HTTPClient's stand-in: the certificates to believe
};
// As the core's: setInsecure() = any certificate; setCACert() = only a chain up to these roots (the
// stand-in hands them to curl, --cacert - Windows' curl checks against only that file).
class WiFiClientSecure : public WiFiClient {
public:
    void setInsecure() { ca_ = nullptr; }
    void setCACert(const char* rootCA) { ca_ = rootCA; }
    const char* simCaPem() const override { return ca_; }
    // As the core's: the last TLS error (mbedtls) and its text. The PC's curl does the TLS here and
    // never fails it the clock's way - none (0, "").
    int lastError(char* buf, size_t size) { if (size) buf[0] = '\0'; return 0; }
private:
    const char* ca_ = nullptr;
};
