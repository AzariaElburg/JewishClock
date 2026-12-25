#pragma once
// PC stand-in (simulator only): real HTTP via the curl.exe that ships with
// Windows, with every answer cached on disk (SIM_HTTP_CACHE) so runs are
// fast and repeatable. Hebcal URLs depend only on date + location, so the
// simulator and the clock get identical data.

#include <Arduino.h>
#include "WiFiClientSecure.h"

#include <string>
#include <cstring>
#include <vector>

#define HTTP_CODE_OK 200
// The library's error codes (HTTPClient.h of Arduino-ESP32 3.3.x) - the stand-in returns -1 where the library
// does: no connection made (refused, silent, the name not found).
#define HTTPC_ERROR_CONNECTION_REFUSED  (-1)
#define HTTPC_ERROR_SEND_HEADER_FAILED  (-2)
#define HTTPC_ERROR_SEND_PAYLOAD_FAILED (-3)
#define HTTPC_ERROR_NOT_CONNECTED       (-4)
#define HTTPC_ERROR_CONNECTION_LOST     (-5)
#define HTTPC_ERROR_NO_STREAM           (-6)
#define HTTPC_ERROR_NO_HTTP_SERVER      (-7)
#define HTTPC_ERROR_TOO_LESS_RAM        (-8)
#define HTTPC_ERROR_ENCODING            (-9)
#define HTTPC_ERROR_STREAM_WRITE        (-10)
#define HTTPC_ERROR_READ_TIMEOUT        (-11)
// The library's own default (HTTPClient.h of Arduino-ESP32 3.3.x: HTTPCLIENT_DEFAULT_TCP_TIMEOUT 5000):
// how long the clock's downloads wait for a connection - the stand-in waits the same for a service that
// is down. Tests ask it (jcsim --tunables / /api/tunables: HTTPCLIENT_DEFAULT_TCP_TIMEOUT).
#define HTTPCLIENT_DEFAULT_TCP_TIMEOUT (5000)

enum followRedirects_t { HTTPC_DISABLE_FOLLOW_REDIRECTS, HTTPC_STRICT_FOLLOW_REDIRECTS, HTTPC_FORCE_FOLLOW_REDIRECTS };

class HTTPClient {
public:
    bool begin(WiFiClient& c, const String& url) { url_ = url; ca_ = c.simCaPem(); headers_.clear(); return true; }
    bool begin(const String& url) { url_ = url; ca_ = nullptr; headers_.clear(); return true; }
    // As the library's (HTTPClient.cpp 3.3.x): both kept, both default HTTPCLIENT_DEFAULT_TCP_TIMEOUT. The connect
    // timeout is how long a connection may take (a failure = -1); the TCP timeout how long the answer may stay
    // silent (a failure after the connection = -11; kept to Sim::HTTP_WATCH_PRECISION_MS by a watcher since 2026-12-21 - curl's
    // own speed limit gave up 0.5-6 s late for a POST). The curl calls (sim_platform.cpp) carry both - until 2026-12-19
    // these were empty and a server that never answered held the clock's one download task 60-300 s, where the real
    // clock gives up after its own 5-20 s.
    void setTimeout(uint16_t timeout) { tcpTimeoutMs_ = timeout; }
    void setConnectTimeout(int32_t connectTimeout) { connectTimeoutMs_ = connectTimeout; }
    void addHeader(const String& k, const String& v) { headers_.push_back(std::string(k.c_str()) + ": " + v.c_str()); }
    // As the core's: the answer's headers asked for before GET(), read after it (case-insensitive name).
    void collectHeaders(const char* keys[], size_t n) { want_.clear(); for (size_t i = 0; i < n; i++) want_.push_back(keys[i]); }
    String header(const char* name) {
        for (auto& kv : got_) if (_stricmp(kv.first.c_str(), name) == 0) return String(kv.second.c_str());
        return String();
    }
    bool hasHeader(const char* name) {   // as the core's: the answer had it (one asked for)
        for (auto& kv : got_) if (_stricmp(kv.first.c_str(), name) == 0) return true;
        return false;
    }
    void setUserAgent(const String& ua) { ua_ = ua.c_str(); }
    void setFollowRedirects(followRedirects_t f) { follow_ = f != HTTPC_DISABLE_FOLLOW_REDIRECTS; mode_ = f; }
    int GET();
    // As the core's (HTTPClient.cpp sendRequest(), 3.3.x), followed one step at a time: a 302/303 as a GET
    // without the body - but with every header the POST had, its Content-Length included (the library adds that
    // to its own list and never takes it off; curl -L dropped both, and the simulator passed what the real clock
    // failed: Google answers such a GET 400 - 2026-12-18); a 301/307 with the same method and body only when
    // forced. Not followed: the redirect itself, its Location kept if asked for.
    int POST(const String& payload);
    String getString() { return body_; }
    int getSize() { return (int)raw_.size(); }
    // As the core's: the body into a stream, in pieces (an update download) - the bytes as
    // they came, zeros included (raw_, not the String).
    int writeToStream(Stream* s) {
        size_t done = 0;
        while (done < raw_.size()) {
            size_t n = raw_.size() - done < 4096 ? raw_.size() - done : 4096;
            if (s->write((const uint8_t*)raw_.data() + done, n) != n) return -10;   // HTTPC_ERROR_STREAM_WRITE
            done += n;
        }
        return (int)done;
    }
    void end() {}
    // The library's own words (HTTPClient.cpp errorToString(), 3.3.x) - until 2026-12-06 "HTTP error -1", so the
    // simulator's log never read as the clock's
    static String errorToString(int code) {
        switch (code) {
            case HTTPC_ERROR_CONNECTION_REFUSED:  return "connection refused";
            case HTTPC_ERROR_SEND_HEADER_FAILED:  return "send header failed";
            case HTTPC_ERROR_SEND_PAYLOAD_FAILED: return "send payload failed";
            case HTTPC_ERROR_NOT_CONNECTED:       return "not connected";
            case HTTPC_ERROR_CONNECTION_LOST:     return "connection lost";
            case HTTPC_ERROR_NO_STREAM:           return "no stream";
            case HTTPC_ERROR_NO_HTTP_SERVER:      return "no HTTP server";
            case HTTPC_ERROR_TOO_LESS_RAM:        return "too less ram";
            case HTTPC_ERROR_ENCODING:            return "Transfer-Encoding not supported";
            case HTTPC_ERROR_STREAM_WRITE:        return "Stream write error";
            case HTTPC_ERROR_READ_TIMEOUT:        return "read Timeout";
            default:                              return String();
        }
    }
private:
    String url_, body_;
    std::string raw_, ua_;
    std::vector<std::string> headers_;
    std::vector<std::string> want_;
    std::vector<std::pair<std::string, std::string>> got_;   // the last answer's headers (of want_)
    int32_t connectTimeoutMs_ = HTTPCLIENT_DEFAULT_TCP_TIMEOUT;
    uint16_t tcpTimeoutMs_ = HTTPCLIENT_DEFAULT_TCP_TIMEOUT;
    bool follow_ = false;
    followRedirects_t mode_ = HTTPC_DISABLE_FOLLOW_REDIRECTS;
    const char* ca_ = nullptr;   // the client's setCACert() roots (nullptr = setInsecure / plain)
    std::string caArg();         // curl's --cacert for them, or ""
    // curl's limits for this client's two timeouts, and the library's code for a curl run that failed (see sim_platform.cpp)
    std::string timeoutArgs(const std::string& infoFile);
    // curl run and watched for the TCP timeout (no data for that long); idleKill = the watcher ended it for that
    int runCurl(const std::string& cmd, const std::vector<std::string>& progressFiles, bool& idleKill);
    int failureCode(int curlExit, const std::string& infoFile, bool idleKill);
    // One request of POST(): curl without -L; the status, the body, every header of the answer (name, value)
    int sendOnce(const std::string& url, const char* method, const std::string* body,
                 const std::vector<std::string>& headers, std::string& data,
                 std::vector<std::pair<std::string, std::string>>& answerHeaders);
};
