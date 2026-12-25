// =============================================================================
// test_http_client_stand_in.cpp - the full simulator's HTTPClient stand-in (sim_platform.cpp, curl.exe) against
// the promises of the library's HTTPClient (Arduino-ESP32 3.3.x) the clock relies on: setConnectTimeout() /
// setTimeout() are kept (both default HTTPCLIENT_DEFAULT_TCP_TIMEOUT), a server that takes the connection and never
// answers is given up on after the TIMEOUT - not after a fixed total (-1 / -11 as the library: no connection /
// no data in time) - N ms after the request was sent (a POST: its body) or after the answer's last byte, not before and
// at most Sim::HTTP_WATCH_PRECISION_MS later -, a download that goes on moving is not cut by a total. Built and run by
// sim/test_http_client_stand_in.py, which starts the servers; the addresses come as arguments.
//
// What is judged (2026-12-21): the stand-in's OWN measure of the interval it controls (Sim::httpWatched: the last data
// the watcher saw to the moment it ended curl) and that the rest of the call's wall time is accounted for by the
// startup (the PC's), the server's pace and that interval - never a bound on the call's wall time. Three versions
// before: the test allowed 5 s and passed a stand-in 4-8 s late; then 400 ms and 1000 ms of wall time, which a PC at
// 60-87% of its cores broke (curl.exe takes 1-4 s to start there) with nothing wrong in the timeout.
//
// Why (2026-12-19): the stand-in ignored both timeouts (curl -m 60 / -m 300). A stand-in mail service shut down
// without closing its socket left the clock's follow-up request hanging 84 s on its one download task, where the real
// clock gives up after 20 s - and a web-ui section behind it failed.
// =============================================================================
#include <Arduino.h>
#include <HTTPClient.h>
#include "sim_platform.h"
#include <chrono>
#include <cstdio>
#include <string>

static int g_failed = 0;
static void check(const char* what, bool ok, long long ms = -1) {
    if (ms >= 0) printf("%s: %s (%lld ms)\n", ok ? "ok   " : "WRONG", what, ms);
    else printf("%s: %s\n", ok ? "ok   " : "WRONG", what);
    if (!ok) g_failed++;
}
static long long nowMs() {
    return std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now().time_since_epoch()).count();
}

// One call and what the stand-in measured of it (Sim::httpWatched, reset before the call).
struct Call { int code; long long wallMs; Sim::HttpWatched w; };
template <class F> static Call timed(F f) {
    Sim::httpWatchReset();
    long long t0 = nowMs(); int code = f(); long long wall = nowMs() - t0;
    return { code, wall, Sim::httpWatched };
}
static long long ms(long long us) { return us / 1000; }
// The three promises about a silent server's give-up, from the stand-in's own measures - never the call's wall time,
// which holds the PC's time to start curl and connect (1-4 s on a PC at 60-87% of its cores, 2026-12-21):
//  1. the watcher ended curl (not curl's own limit), once;
//  2. the interval it controls - the last data (or the request's end) to ending curl - is N, never less, at most
//     Sim::HTTP_WATCH_PRECISION_MS more (how it was measured: sim_platform.h, sim/http_watch_load.py);
//  3. the call's time is accounted for: wall - startup (the PC's) - server pace - that interval stays within
//     Sim::HTTP_CALL_OUTSIDE_MS. The old stand-in (curl's --speed-limit, averaging both directions over several
//     seconds) gave up a POST of 3 bytes with N = 1 s after 4.1 s: nothing of that is startup, server or watched.
static void giveUp(const char* what, const Call& c, long long timeoutMs, long long serverMinMs = 0) {
    char line[200];
    const long long watched = ms(c.w.watchedUs), startup = ms(c.w.startupUs), server = ms(c.w.serverUs);
    const long long outside = c.wallMs - startup - server - watched;
    snprintf(line, sizeof(line), "%s: -11 (call %lld ms = startup %lld + server %lld + watched %lld + outside %lld)", what, c.wallMs,
             startup, server, watched, outside);
    check(line, c.code == HTTPC_ERROR_READ_TIMEOUT);
    snprintf(line, sizeof(line), "... the watcher ended curl once (runs %d, ended by the watcher %d)", c.w.runs, c.w.killed);
    check(line, c.w.runs == 1 && c.w.killed == 1);
    snprintf(line, sizeof(line), "... %lld ms from the last data to ending curl: %lld..%lld", watched, timeoutMs, timeoutMs + Sim::HTTP_WATCH_PRECISION_MS);
    check(line, c.w.watchedUs >= timeoutMs * 1000 && c.w.watchedUs <= (timeoutMs + Sim::HTTP_WATCH_PRECISION_MS) * 1000);
    snprintf(line, sizeof(line), "... the call's other time is accounted for (outside %lld ms, at most %d)", outside, Sim::HTTP_CALL_OUTSIDE_MS);
    check(line, outside <= Sim::HTTP_CALL_OUTSIDE_MS);
    if (serverMinMs > 0) {   // a server that spoke before going quiet: its pace was seen (the interval did not start at the request)
        // (the marker is stamped by the pipe's reader the moment curl writes it, the data of a file when the watcher's look
        // SEES it - up to the poll late; the documented precision is allowed besides, either way. Loop 3 pass 1,
        // 2026-12-21, under a full pass's load: 474 ms seen for a pause of 500 ms, against a bound of 485 that allowed
        // the poll alone - the watcher then ran at the priority it inherited, since 2026-12-23 it does not)
        const long long paceAllowedMs = Sim::HTTP_WATCH_POLL_MS + Sim::HTTP_WATCH_PRECISION_MS;
        snprintf(line, sizeof(line), "... the server's own pace seen: %lld ms (at least %lld)", server, serverMinMs - paceAllowedMs);
        check(line, server >= serverMinMs - paceAllowedMs);
    } else {   // a server that never says a word: no data after the request
        snprintf(line, sizeof(line), "... no data after the request (server pace %lld ms, at most %d)", server, Sim::HTTP_CALL_OUTSIDE_MS);
        check(line, server <= Sim::HTTP_CALL_OUTSIDE_MS);
    }
}

int main(int argc, char** argv) {
    if (argc < 9) { printf("usage: silent_url refused_url ok_url trickle_url stall_url redirect_url cache_dir stall_pause_ms\n"); return 2; }
    const std::string silent = argv[1], refused = argv[2], okUrl = argv[3], trickle = argv[4], stall = argv[5], redirect = argv[6];
    Sim::httpCacheDir = argv[7];
    const long long stallPauseMs = atoll(argv[8]);   // the server's own pause between its headers and its 10 bytes (the .py's)
    Sim::liveNetwork = true;   // the real download, as jcclock's

    if (argc >= 10) {   // MEASURING MODE (2026-12-23, sim/http_watch_load.py): the same silent POST again and again, one line each -
        // never part of the test. How late the watcher ends curl is measured here, under the conditions it has to hold in.
        const int runs = atoi(argv[9]);
        for (int i = 0; i < runs; i++) {
            HTTPClient h; h.begin(silent); h.setTimeout(1000);
            const String body(std::string(24, 'b').c_str());
            Call c = timed([&] { return h.POST(body); });
            const long long outside = c.wallMs - ms(c.w.startupUs) - ms(c.w.serverUs) - ms(c.w.watchedUs);
            printf("RUN %d code %d killed %d watched_us %lld startup_us %lld server_us %lld tail_us %lld outside_ms %lld fallbacks %d\n", i,
                   c.code, c.w.killed, c.w.watchedUs, c.w.startupUs, c.w.serverUs, c.w.tailUs, outside, Sim::httpWatcherFallbacks);
            fflush(stdout);
        }
        return 0;
    }

    {   // the defaults, as the library's
        HTTPClient h;
        check("the library's default: both timeouts 5000 ms", HTTPCLIENT_DEFAULT_TCP_TIMEOUT == 5000);
    }
    // The library gives up N ms (setTimeout) after the request was sent (a POST: its body) or the answer's last byte.
    {   // a server that took the connection and never answers: -11 after the TCP timeout, not a fixed minute
        HTTPClient h; h.begin(silent); h.setTimeout(2000);
        giveUp("GET to a silent server (setTimeout 2 s)", timed([&] { return h.GET(); }), 2000);
    }
    {
        HTTPClient h; h.begin(silent); h.setTimeout(1000);
        giveUp("POST (3 bytes) to a silent server (setTimeout 1 s)", timed([&] { return h.POST("a=1"); }), 1000);
    }
    {   // bodies the earlier check did not have: the speed limit counted every uploaded byte as progress
        const std::pair<int, int> cases[] = { { 24, 1000 }, { 200, 1500 }, { 6000, 1000 } };   // body bytes, setTimeout ms
        for (const auto& c : cases) {
            HTTPClient h; h.begin(silent); h.setTimeout((uint16_t)c.second);
            char what[96];
            snprintf(what, sizeof(what), "POST (%d bytes) to a silent server (setTimeout %d ms)", c.first, c.second);
            const String body(std::string(c.first, 'b').c_str());
            giveUp(what, timed([&] { return h.POST(body); }), c.second);
        }
    }
    {   // an answer that stops half way (its headers, 10 of 40 bytes stallPauseMs later, then nothing): N after its LAST byte
        HTTPClient h; h.begin(stall); h.setTimeout(1000);
        giveUp("GET of an answer that stops half way (setTimeout 1 s)", timed([&] { return h.GET(); }), 1000, stallPauseMs);
    }
    {   // a redirect, the next request to a silent server: the timeout counts from that request
        HTTPClient h; h.begin(redirect); h.setTimeout(1000); h.setFollowRedirects(HTTPC_STRICT_FOLLOW_REDIRECTS);
        giveUp("GET redirected to a silent server (setTimeout 1 s)", timed([&] { return h.GET(); }), 1000);
    }
    {   // nothing listening: no connection at once, -1
        HTTPClient h; h.begin(refused); h.setTimeout(20000);
        Call c = timed([&] { return h.GET(); });
        check("GET to a closed port: connection refused -1", c.code == HTTPC_ERROR_CONNECTION_REFUSED, c.wallMs);
        check("... curl ended by itself, the watcher never ended it", c.w.runs == 1 && c.w.killed == 0);
        check("... at once, not after the TCP timeout (20 s)", c.wallMs < 20000, c.wallMs);
    }
    {   // an answering server
        HTTPClient h; h.begin(okUrl); h.setTimeout(2000);
        int code = h.GET();
        check("GET to an answering server: 200 and its body", code == 200 && h.getString() == "hello");
    }
    {   // an answer that keeps coming, longer than the timeout in all: no total limit (the library has none)
        const int trickleTimeoutMs = 2000;
        HTTPClient h; h.begin(trickle); h.setTimeout(trickleTimeoutMs);
        Call c = timed([&] { return h.GET(); });
        check("GET of an answer that trickles for longer than the timeout: 200, complete", c.code == 200 && h.getSize() == 80, c.wallMs);
        check("... the watcher never ended it", c.w.killed == 0);
        check("... took longer than the timeout in all", c.wallMs > trickleTimeoutMs, c.wallMs);
    }
    // the watcher's clock starts at curl's own "request sent" line; if curl's wording changed it fell back to the connect timeout
    check("the watcher always saw curl say its request was sent (no fallback)", Sim::httpWatcherFallbacks == 0);
    printf(g_failed ? "%d WRONG\n" : "ALL CORRECT\n", g_failed);
    return g_failed ? 1 : 0;
}
