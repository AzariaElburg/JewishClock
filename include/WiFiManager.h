#pragma once

#include <Arduino.h>
#include <WiFi.h>
#include <DNSServer.h>
#include <ESPAsyncWebServer.h>
#include <vector>
#include "Storage.h"

enum class WiFiState {
    IDLE,
    STA_CONNECTING,
    STA_CONNECTED,
    AP_PORTAL,
    RESTART_PENDING
};

class WiFiManager {
public:
    static void begin(AppConfig& cfg);
    static void loop();
    static String getStatusMessage();
    // The clock's own Wi-Fi's password: AP_PASSWORD_DEFAULT, or - when that is
    // "" - this clock's own, made at random the first time it is needed and
    // saved (Config.h). Any task: the check and the making are one step (its own lock).
    static const char* apPassword();
    static String      ownWifiName();   // the clock's own Wi-Fi up now: its synced one (the clock's name) or the setup one
    static bool   isApActive();
    // The clock's own Wi-Fi is up as its synchronized AP (projectName, the
    // full page - startAP()), not the setup one (startAPPortal()). Stays up
    // while the home network is gone. Any task, no lock (web filters ask).
    static bool   syncedApUp();
    // How long no known network has been joined: 0 while connected, else ms
    // since the last connection (since startup if none yet). Main loop only.
    static int64_t  offlineForMs();
    // The known network being joined (or joined); "" while still choosing.
    static String joiningSsid();
    // Join known network `slot` now ("Connect" on the page; any task). Returns the ask's number; its answer -
    // on that network, or why not - is connectResult() once its ask is >= that number (2026-12-12: the page
    // showed "Connecting..." and only ever learned of success).
    static uint32_t requestConnect(int slot);
    struct ConnectResult { uint32_t ask = 0; bool ok = false; String why; };
    static ConnectResult connectResult();
    // The known network the clock is connected to now (0..WIFI_NETWORKS-1),
    // -1 while not connected. Any task.
    static int connectedSlot();

    // Networks heard on the air, for the settings page's "Network name" list
    // (any task). True = `out` is a recent list (strongest first, one entry
    // per name, hidden networks left out; may be empty); false = a scan is
    // asked for or running - ask again shortly (rescan: not the recent list,
    // a new scan). loop() runs it when no scan of its own is running
    // (serviceListScan()).
    struct HeardNetwork { String ssid; int rssi; bool secure; };
    static bool heardNetworks(std::vector<HeardNetwork>& out, bool rescan = false);

    // The clock's name is its own Wi-Fi's name (the user, 2026-11-28): two clocks may not share one.
    // nameProblem() (web task, a new name; a restore's too): "" = free - or no scan possible now (connecting;
    // the routine check follows); else why not, in the clock's words (the last scan failed: "could not check",
    // never "free"); retryS > 0 = a scan is on its way, ask again then. Another network with this clock's name heard by a scan: Problems.h "name" (Settings
    // until gone and seen, the screen's "Error - see Settings" until "OK, seen").
    // rescan: a new scan first, not the list of the last NAME_LIST_FRESH_MS (a restore: the other clock may
    // have been switched off a minute ago)
    static String nameProblem(const String& name, int& retryS, bool rescan = false);

    // ── Read-only diagnostic counters (added for the networking-reliability
    //    investigation; purely observational, no effect on control flow) ──
    static uint32_t getDisconnectCount();
    static uint32_t getReconnectCount();
    static uint32_t getApRebuildCount();
    static uint32_t getLastReconnectChainMs();

private:
    static void WiFiEventHandler(WiFiEvent_t event, WiFiEventInfo_t info);
    static void startAP(AppConfig& cfg);
    static void startAPPortal(AppConfig& cfg);
    static void connectSTA(AppConfig& cfg);
    static void serviceRoaming();   // move to a clearly stronger access point if the signal stays weak
    static void servicePickScan();  // several known networks: join the strongest once the scan is done
    static void serviceListScan();  // the settings page asked which networks are around
    static bool hasValidCredentials(const AppConfig& cfg);
    static void setState(WiFiState newState);
};
