#pragma once

#include <Arduino.h>
#include <ESPAsyncWebServer.h>
#include "Storage.h"
#include "Access.h"

class WebUI {
public:
    // Initializes the server in PSRAM and sets up routes
    static void begin(AppConfig& cfg, EventList& events);
    static void startServer(AppConfig& cfg);

    // Requests an mDNS (re)check on the next loop() tick after `mdnsHost`'s
    // STA connection is confirmed - see the comment on the call site in
    // WiFiManager.cpp's STA_CONNECTED case for why this needs to fire on
    // every reconnect, not just the first one.
    static void scheduleMdnsRecheck(const String& mdnsHost);
    static void sendJson(AsyncWebServerRequest* req, const JsonDocument& doc);
    // The page files changed (an update put new ones in place, Updater.cpp):
    // what the server knew about them (gzip, ETag) is looked up again.
    static void webFilesChanged();

    // Count of JSON API responses sent since boot - a safe proxy for request
    // volume (see sendJson()'s comment for why this isn't a raw socket count).
    static uint32_t getJsonResponsesSent();
    // Every request a route handler was started for since boot - refused ones too (the hourly health record's
    // "webRequests"; counted in route()'s one wrapper). 64-bit: it only grows.
    static uint64_t requestsHandled();

    // Provides access to the shared server instance
    static AsyncWebServer* getAsyncServer();

    // EVERY route is registered here (Access.h; scripts/check_rules.py stops a build with server->on() or
    // onNotFound() anywhere else): its Need is checked before the handler, and before each piece of an
    // upload or body - a refused upload writes nothing.
    static AsyncCallbackWebHandler& route(Access::Need need, const char* uri, WebRequestMethodComposite method,
                                          ArRequestHandlerFunction onRequest, ArUploadHandlerFunction onUpload = nullptr,
                                          ArBodyHandlerFunction onBody = nullptr);
    static void notFound(ArRequestHandlerFunction fn);   // the catch-all: a page's Need

    // EVERY refusal (4xx/5xx) goes through these (2026-12-02, the user: what, why, with which
    // parameters): refuse() sends it and logs it; logRefusal() only logs, for a response built by
    // hand (headers). One line per route and code, then at most one per REFUSAL_LOG_GAP_MS (WebUI.cpp)
    // with how many were not written. The path without its query (no secrets), never the body.
    static void refuse(AsyncWebServerRequest* req, int code, const String& why, const char* type = "text/plain");
    static void logRefusal(AsyncWebServerRequest* req, int code, const String& why);

    // Handles any background server tasks
    static void loop();
    // Before a restart (Restart.h writeBeforeRestart): what waits for a still screen, written now
    static void writeWaiting();
    static bool writeIsWaiting();   // page changes wait for their quiet moment (/api/status writesWaiting)

private:
    // We use a pointer so we can allocate the actual server object 
    // into the 8MB PSRAM during the begin() call.
    static AsyncWebServer* g_server;
};