// =============================================================================
// sim_win.cpp - Windows calls the stand-ins need (simulator only, 2026-11-15).
// Kept apart from sim_platform.cpp: <windows.h> and the Arduino stand-ins don't mix.
//
// simRun(): a helper program (curl, for the clock's downloads) started WITHOUT the clock's
//   open files. system() hands every open file to the child; while curl ran (a download,
//   ~1 s) it held the picture the clock was just writing, and the flash stand-in could
//   neither rename nor remove it - "Could not save the picture" in a full run (resilience
//   pictures_fill, 2026-11-14 and -15, always at the moment the calendar's second download
//   started). Proven with a small program: a file open while system() starts a child can't
//   be renamed until the child ends. The clock's flash has no such thing.
// simWhoHolds(): which processes have a file open (Windows' Restart Manager, loaded at run
//   time - no extra library), said when a rename/remove of the flash stand-in fails.
// =============================================================================
#include <windows.h>
#include <restartmanager.h>
#include "sim_disk_call.h"
#include "sim_platform.h"   // Sim::HTTP_WATCH_POLL_MS
#include <string>
#include <vector>

// The PC's time now (UTC ms since 1970, to 0.1 us) - Windows' precise read of the system clock, which
// the tests' time servers serve (sim/pc_time.py, the same call). For /state "pcUtcMs" (2026-11-30): read
// right beside the clock's own time, so the tests compare the two at one instant. Measured from outside,
// the reading's moment was unknown - /state waits for the main loop's pass (the clock lock, up to ~30 ms)
// before it reads, and a reading taken as "halfway through the request" put the clock up to 28 ms ahead.
double simPcUtcMs() {
    FILETIME ft;
    GetSystemTimePreciseAsFileTime(&ft);
    ULONGLONG t = ((ULONGLONG)ft.dwHighDateTime << 32) | ft.dwLowDateTime;
    return (double)(t - 116444736000000000ULL) / 10000.0;
}

// A rename that replaces the target as LittleFS does - whoever has it open for reading (2026-12-01: a test
// reading the calendar file made the clock's save fail, "Permission denied"). POSIX semantics (Windows 10
// 1607+): readers that opened with delete-sharing keep their old copy, the name points at the new file.
// Without POSIX support: a plain replacing move. `err`: Windows' code and words on failure.
static std::wstring simWide(const std::string& s) {
    int n = MultiByteToWideChar(CP_UTF8, 0, s.c_str(), -1, nullptr, 0);
    std::wstring w(n > 0 ? n - 1 : 0, L'\0');
    if (n > 1) MultiByteToWideChar(CP_UTF8, 0, s.c_str(), -1, &w[0], n);
    return w;
}
bool simRenameReplace(const std::string& from, const std::string& to, std::string& err) {
    std::wstring wf = simWide(from), wt = simWide(to);
    wchar_t full[MAX_PATH * 4];
    DWORD len = GetFullPathNameW(wt.c_str(), MAX_PATH * 4, full, nullptr);
    HANDLE h = CreateFileW(wf.c_str(), DELETE | SYNCHRONIZE, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                           nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h != INVALID_HANDLE_VALUE && len > 0 && len < MAX_PATH * 4) {
        struct RenameInfoEx { DWORD Flags; HANDLE RootDirectory; DWORD FileNameLength; WCHAR FileName[1]; };
        size_t size = sizeof(RenameInfoEx) + len * sizeof(WCHAR);
        std::vector<unsigned char> buf(size, 0);
        RenameInfoEx* ri = reinterpret_cast<RenameInfoEx*>(buf.data());
        ri->Flags = 0x1 | 0x2;   // FILE_RENAME_FLAG_REPLACE_IF_EXISTS | FILE_RENAME_FLAG_POSIX_SEMANTICS
        ri->RootDirectory = nullptr;
        ri->FileNameLength = len * sizeof(WCHAR);
        memcpy(ri->FileName, full, len * sizeof(WCHAR));
        BOOL ok = SetFileInformationByHandle(h, (FILE_INFO_BY_HANDLE_CLASS)22 /* FileRenameInfoEx */, ri, (DWORD)size);
        DWORD e = ok ? 0 : GetLastError();
        CloseHandle(h);
        if (ok) return true;
        if (e != ERROR_INVALID_PARAMETER && e != ERROR_NOT_SUPPORTED) {
            err = std::to_string(e) + ": rename refused";
            return false;
        }
    } else if (h != INVALID_HANDLE_VALUE) {
        CloseHandle(h);
    }
    if (MoveFileExW(wf.c_str(), wt.c_str(), MOVEFILE_REPLACE_EXISTING)) return true;
    err = std::to_string(GetLastError()) + ": rename refused";
    return false;
}

// The other half of simRenameReplace(): a whole file read with delete-sharing, so its reader never blocks a
// replace of it - by this process or another (2026-12-05: the supervisor's /state read ota.json with a plain
// stream while the bootloader replaced it; the replace was refused unseen and "on trial" lost). false: no file.
bool simReadShared(const std::string& path, std::string& out) {
    HANDLE h = CreateFileW(simWide(path).c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                           nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) return false;
    out.clear();
    char buf[4096];
    DWORD got = 0;
    while (ReadFile(h, buf, sizeof(buf), &got, nullptr) && got > 0) out.append(buf, got);
    CloseHandle(h);
    return true;
}

// A small file written whole and put in place as the flash does - never half there, never lost unseen: a
// refused replace stops the simulator, saying so (the real flash has no such failure to pass on).
void simWriteReplace(const std::string& path, const std::string& content) {
    std::string tmp = path + ".tmp" + std::to_string(GetCurrentProcessId()), err;
    SimDiskCall disk("write file", path.c_str());   // the PC's disk (sim_disk_call.h)
    FILE* f = _wfopen(simWide(tmp).c_str(), L"wb");
    bool ok = f && fwrite(content.data(), 1, content.size(), f) == content.size();
    if (f) ok = fclose(f) == 0 && ok;
    if (!ok || !simRenameReplace(tmp, path, err)) {
        fprintf(stderr, "[sim] write of %s FAILED (%s) - stopping: the flash would not lose it\n", path.c_str(),
                ok ? err.c_str() : "could not write its new copy");
        fflush(stderr);
        abort();
    }
}

// The command's exit code, -1 if it could not be started. No shell: no redirections in cmd.
int simRun(const std::string& cmd) {
    STARTUPINFOA si{}; si.cb = sizeof(si);
    PROCESS_INFORMATION pi{};
    std::vector<char> line(cmd.begin(), cmd.end()); line.push_back(0);
    if (!CreateProcessA(nullptr, line.data(), nullptr, nullptr, FALSE /* no handles passed on */, CREATE_NO_WINDOW,
                        nullptr, nullptr, &si, &pi))
        return -1;
    WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD code = 1;
    GetExitCodeProcess(pi.hProcess, &code);
    CloseHandle(pi.hProcess); CloseHandle(pi.hThread);
    return (int)code;
}

// ── simRunWatched(): curl with the library's idea of "no data for that long" (2026-12-21, rebuilt 2026-12-23) ──────────
// Arduino's HTTPClient gives up N ms (setTimeout) after the LAST data: for a request, after it was sent (a POST: after
// its body); for an answer, after its last byte. curl's own --speed-limit/--speed-time is not that: it averages the
// bytes of BOTH directions over a window of several seconds - measured 2026-12-21 against a server that accepts and
// never answers, setting 1 s: GET 1.1-2.1 s, POST of 3 bytes 4.1 s, of 30 bytes 8.1 s (0.5-6 s later than the
// library). So curl gets no speed limit here; this watches it instead:
//   - the request is "sent" when curl's verbose output (read from a pipe, curl -v: stderr) says so - "Request completely
//     sent off" / "upload completely sent off: N bytes" - which also comes after the connection and any TLS handshake,
//     as the library's clock starts after those; an "Issue another request" (a redirect) starts it over;
//   - data came when the verbose output grew (headers, "[N bytes data]" lines) or a file curl writes - the header
//     dump and the body, with curl -N so every write is flushed - grew;
//   - N ms after the last of these, curl is ended (TerminateProcess, exit code 28 = curl's own "operation timed out"
//     is returned, idleKill is set - the caller says -11, as curl's time_connect isn't written for a killed curl).
// How it keeps that time (2026-12-23: the first watcher, a 15 ms poll at the priority it inherited, ended curl 1166 ms
// after the data for N = 1000 in a night loop's pass, and twice on 2026-12-21 - measured with sim/http_watch_load.py, the
// numbers are in sim_platform.h):
//   - the verbose pipe is read by a thread of its own that blocks in ReadFile and stamps the steady clock the moment curl
//     writes a line - the marker, redirects and data are taken where they happen, not at a poll;
//   - the calling thread waits for the exact deadline (last data + N): a high-resolution waitable timer (not a 15.6 ms
//     tick; timeBeginPeriod(1) where Windows has none), together with curl's exit and the reader's news;
//   - both run at THREAD_PRIORITY_TIME_CRITICAL while they watch: the process they sit in is started by run_all_tests.py
//     at BELOW_NORMAL, and the same thread at its inherited priority waited behind the browsers' and the drills' threads
//     (restored on every way out - WatchPriority). A real timeout is kept by lwIP's/the chip's timer, never a PC's scheduler;
//   - the files curl writes are looked at every Sim::HTTP_WATCH_POLL_MS by handles kept open (no CreateFile per look: it
//     could wait on the disk or a virus scanner while the deadline passed). Their data is stamped when SEEN (up to that
//     poll after it happened - never early); before ending curl they are looked at once more.
// Never early: a moment is seen after it happened, so the end comes N ms after the moment SEEN, 0-POLL_MS (files) later
// than N after the data itself, plus the file system's own delay. If curl's wording ever changed and the "sent" line
// never came, the clock starts the connect timeout after curl's first word (curl has stopped itself by then if it had
// not connected) - `markerSeen` is false then, and the stand-in's test fails on it. Counted from curl's FIRST WORD, not
// from the process's start (the first watcher): on a PC that does not run curl for seconds (16 below-normal burners +
// 4 normal, 8 cores: curl said nothing for 13 s) the connect timeout had passed before curl ran at all, and the idle
// clock then killed a curl that had not even tried (3 of 136 runs) - an old watcher only escaped it by being as late.
// A killed curl gets HIGH priority first: its threads must run to leave, and below normal on a busy PC that took up to
// 6.3 s (3 ms after the change; times[3], measured).
// The pipe is handed to curl alone (PROC_THREAD_ATTRIBUTE_HANDLE_LIST): like simRun, no file of the clock's goes with it.
// What the run measured is handed back in `times` (microseconds, from one steady clock - QueryPerformanceCounter; the
// 15.6 ms GetTickCount64 this used until 2026-12-21 could end a wait up to a tick EARLY), and sums to the run's whole
// length: [0] startup = from the call to curl's first "sent" line (the whole run if none came), [1] server = from that
// line to the last data the watcher saw, [2] watched = from that last data to the moment the watcher ended curl (0 if
// curl ended by itself - the one number the stand-in controls; the detection of the data is inside it), [3] tail = from
// there to curl gone. A test judges these, never the wall time of a call (a loaded PC takes seconds to start a process;
// that is the PC's, not the stand-in's).
// === TUNABLES ===
// (the poll: Sim::HTTP_WATCH_POLL_MS, sim_platform.h - the test needs it)
namespace {
long long watchNowUs() {   // the steady clock, microseconds
    static const long long hz = [] { LARGE_INTEGER f{}; QueryPerformanceFrequency(&f); return (long long)f.QuadPart; }();
    LARGE_INTEGER c{}; QueryPerformanceCounter(&c);
    return (long long)((c.QuadPart / hz) * 1000000LL + (c.QuadPart % hz) * 1000000LL / hz);
}

// What the reader thread and the waiting one share, under `cs`.
struct WatchShared {
    CRITICAL_SECTION cs;
    HANDLE rd = nullptr;                 // curl's verbose output
    HANDLE changed = nullptr;            // set by the reader after each look at the pipe (auto-reset)
    std::string text;                    // the tail of curl's verbose output, enough to find a line cut between two reads
    bool armed = false;                  // the request has been sent: the idle clock runs
    bool markerSeen = false;             // ... because curl said so (not by the connect timeout)
    bool stopped = false;                // the waiter has decided to end curl: no more news is taken
    long long spokeAt = -1;              // curl's first word of this request (a redirect's next one), -1 = not yet: it may still wait for the PC to run it
    long long lastData = 0;
    long long firstSent = -1;            // the first "sent" line seen
    WatchShared() { InitializeCriticalSection(&cs); }
    ~WatchShared() { DeleteCriticalSection(&cs); }
};

// Everything curl says, taken the moment it is written (the stamp is the reader's own - a blocking ReadFile returns when
// the line is there).
DWORD WINAPI watchReadPipe(LPVOID param) {
    WatchShared& s = *static_cast<WatchShared*>(param);
    SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_TIME_CRITICAL);
    char buf[4096];
    DWORD got = 0;
    while (ReadFile(s.rd, buf, sizeof(buf), &got, nullptr) && got > 0) {
        const long long now = watchNowUs();
        EnterCriticalSection(&s.cs);
        if (!s.stopped) {
            s.text.append(buf, got);
            bool redirected = false;
            if (s.text.find("Issue another request") != std::string::npos) {   // a redirect: the next request's clock starts when it is sent
                s.armed = false;
                s.spokeAt = -1;
                redirected = true;
                s.text.erase(0, s.text.find("Issue another request") + 21);
            }
            if (!redirected && s.spokeAt < 0) s.spokeAt = now;
            if (s.text.find("completely sent off") != std::string::npos) {
                s.armed = true; s.markerSeen = true; s.lastData = now;
                if (s.firstSent < 0) s.firstSent = now;
                s.text.erase(0, s.text.find("completely sent off") + 19);
            } else if (s.armed) {
                s.lastData = now;   // any other word of curl's is data
            }
            if (s.text.size() > 8192) s.text.erase(0, s.text.size() - 256);
        }
        LeaveCriticalSection(&s.cs);
        SetEvent(s.changed);
    }
    return 0;
}

// The calling thread at the highest priority a normal process may have while it watches; whatever way the function is left.
struct WatchPriority {
    HANDLE thread = GetCurrentThread();
    int before = GetThreadPriority(GetCurrentThread());
    WatchPriority() { SetThreadPriority(thread, THREAD_PRIORITY_TIME_CRITICAL); }
    ~WatchPriority() { SetThreadPriority(thread, before); }
};

// A timer that fires within about a millisecond. Windows 10 (1803) has high-resolution ones; before that a plain timer
// with the system tick raised to 1 ms for as long as the watcher lives.
struct WatchTimer {
    HANDLE h = nullptr;
    UINT (WINAPI* endPeriod)(UINT) = nullptr;
    WatchTimer() {
        h = CreateWaitableTimerExW(nullptr, nullptr, 0x00000002 /* CREATE_WAITABLE_TIMER_HIGH_RESOLUTION */, SYNCHRONIZE | TIMER_MODIFY_STATE);
        if (h) return;
        h = CreateWaitableTimerW(nullptr, FALSE, nullptr);
        if (HMODULE mm = LoadLibraryA("winmm.dll")) {
            auto begin = reinterpret_cast<UINT (WINAPI*)(UINT)>(reinterpret_cast<void*>(GetProcAddress(mm, "timeBeginPeriod")));
            auto end = reinterpret_cast<UINT (WINAPI*)(UINT)>(reinterpret_cast<void*>(GetProcAddress(mm, "timeEndPeriod")));
            if (begin && end && begin(1) == 0) endPeriod = end;
        }
    }
    ~WatchTimer() { if (endPeriod) endPeriod(1); if (h) CloseHandle(h); }
    void setIn(long long us) {   // once, `us` from now
        LARGE_INTEGER due; due.QuadPart = -(us < 1 ? 1 : us) * 10;   // 100 ns units, negative = relative
        SetWaitableTimer(h, &due, 0, nullptr, nullptr, FALSE);
    }
};
}  // namespace

int simRunWatched(const std::string& cmd, const std::vector<std::string>& progressFiles, int connectMs, int idleMs,
                  bool& idleKill, bool& markerSeen, long long times[4]) {
    idleKill = false;
    markerSeen = false;
    for (int i = 0; i < 4; i++) times[i] = 0;
    const long long callAt = watchNowUs();
    SECURITY_ATTRIBUTES sa{}; sa.nLength = sizeof(sa); sa.bInheritHandle = TRUE;
    HANDLE rd = nullptr, wr = nullptr;
    if (!CreatePipe(&rd, &wr, &sa, 0)) return -1;
    SetHandleInformation(rd, HANDLE_FLAG_INHERIT, 0);
    HANDLE nul = CreateFileA("NUL", GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa, OPEN_EXISTING, 0, nullptr);
    SIZE_T attrSize = 0;
    InitializeProcThreadAttributeList(nullptr, 1, 0, &attrSize);
    std::vector<char> attrBuf(attrSize);
    LPPROC_THREAD_ATTRIBUTE_LIST attrs = reinterpret_cast<LPPROC_THREAD_ATTRIBUTE_LIST>(attrBuf.data());
    HANDLE inherit[2] = { wr, nul };
    bool ready = nul != INVALID_HANDLE_VALUE && InitializeProcThreadAttributeList(attrs, 1, 0, &attrSize) &&
                 UpdateProcThreadAttribute(attrs, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST, inherit, sizeof(inherit), nullptr, nullptr);
    STARTUPINFOEXA si{}; si.StartupInfo.cb = sizeof(si);
    si.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
    si.StartupInfo.hStdInput = nul; si.StartupInfo.hStdOutput = nul; si.StartupInfo.hStdError = wr;
    si.lpAttributeList = attrs;
    PROCESS_INFORMATION pi{};
    std::vector<char> line(cmd.begin(), cmd.end()); line.push_back(0);
    BOOL started = ready && CreateProcessA(nullptr, line.data(), nullptr, nullptr, TRUE, CREATE_NO_WINDOW | EXTENDED_STARTUPINFO_PRESENT,
                                           nullptr, nullptr, &si.StartupInfo, &pi);
    if (ready) DeleteProcThreadAttributeList(attrs);
    CloseHandle(wr);
    if (nul != INVALID_HANDLE_VALUE) CloseHandle(nul);
    if (!started) { CloseHandle(rd); return -1; }

    WatchPriority critical;   // until the function is left, however
    WatchTimer timer;
    WatchShared sh;
    sh.rd = rd;
    sh.changed = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    sh.lastData = watchNowUs();
    HANDLE reader = CreateThread(nullptr, 0, watchReadPipe, &sh, 0, nullptr);
    if (!reader || !sh.changed) {   // no watcher, no curl
        TerminateProcess(pi.hProcess, 28);
        WaitForSingleObject(pi.hProcess, INFINITE);
        if (reader) { WaitForSingleObject(reader, INFINITE); CloseHandle(reader); }
        if (sh.changed) CloseHandle(sh.changed);
        CloseHandle(pi.hProcess); CloseHandle(pi.hThread); CloseHandle(rd);
        return -1;
    }

    // The files curl writes: handles kept open once the file exists (sharing everything, asking for no access), the size
    // by the handle (a directory entry's lags).
    std::vector<HANDLE> files(progressFiles.size(), INVALID_HANDLE_VALUE);
    std::vector<long long> sizes(progressFiles.size(), -1);
    auto sizeOf = [&](size_t i) -> long long {
        if (files[i] == INVALID_HANDLE_VALUE)
            files[i] = CreateFileW(simWide(progressFiles[i]).c_str(), 0, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr, OPEN_EXISTING, 0, nullptr);
        if (files[i] == INVALID_HANDLE_VALUE) return -1;
        LARGE_INTEGER n{};
        return GetFileSizeEx(files[i], &n) ? (long long)n.QuadPart : -1;
    };
    const long long idleUs = (long long)idleMs * 1000, connectUs = (long long)connectMs * 1000;
    const long long pollUs = (long long)Sim::HTTP_WATCH_POLL_MS * 1000;
    long long killedAt = -1;   // the moment the watcher ended curl
    for (;;) {
        bool data = false;
        for (size_t i = 0; i < files.size(); i++) {
            const long long n = sizeOf(i);
            if (n != sizes[i]) { sizes[i] = n; if (n > 0) data = true; }
        }
        long long wakeIn;
        EnterCriticalSection(&sh.cs);
        const long long now = watchNowUs();
        if (sh.armed && data) sh.lastData = now;
        // the wording changed, or a redirect's request never said so: curl has been talking for the connect timeout and not said "sent"
        if (!sh.armed && sh.spokeAt >= 0 && now - sh.spokeAt >= connectUs) { sh.armed = true; sh.lastData = now; }
        const bool ended = WaitForSingleObject(pi.hProcess, 0) == WAIT_OBJECT_0;
        if (ended) { LeaveCriticalSection(&sh.cs); break; }
        if (sh.armed && now - sh.lastData >= idleUs) {
            killedAt = watchNowUs();
            sh.stopped = true;
            SetPriorityClass(pi.hProcess, HIGH_PRIORITY_CLASS);   // curl's threads must run to leave: below normal on a busy PC that took up to 6 s (measured)
            TerminateProcess(pi.hProcess, 28);
            idleKill = true;
            LeaveCriticalSection(&sh.cs);
            break;
        }
        // until curl speaks there is no deadline (curl's own connect timeout ends it - once the PC runs it)
        const long long deadline = sh.armed ? sh.lastData + idleUs : sh.spokeAt >= 0 ? sh.spokeAt + connectUs : now + pollUs;
        wakeIn = deadline - now < pollUs ? deadline - now : pollUs;
        LeaveCriticalSection(&sh.cs);
        HANDLE waits[3] = { pi.hProcess, sh.changed, timer.h };
        if (timer.h) {
            timer.setIn(wakeIn);
            WaitForMultipleObjects(3, waits, FALSE, INFINITE);
        } else {
            WaitForMultipleObjects(2, waits, FALSE, (DWORD)((wakeIn + 999) / 1000));
        }
    }
    WaitForSingleObject(pi.hProcess, INFINITE);   // a killed one: until it is gone
    if (WaitForSingleObject(reader, 5000) != WAIT_OBJECT_0) {   // the pipe closes with curl; this only if something else held it
        CancelSynchronousIo(reader);
        WaitForSingleObject(reader, INFINITE);
    }
    const long long endAt = watchNowUs();
    markerSeen = sh.markerSeen;
    if (sh.firstSent < 0) { times[0] = endAt - callAt; }   // no "sent" line: all of it is startup
    else {
        times[0] = sh.firstSent - callAt;
        times[1] = sh.lastData - sh.firstSent;
        times[2] = killedAt >= 0 ? killedAt - sh.lastData : 0;
        times[3] = endAt - (killedAt >= 0 ? killedAt : sh.lastData);
    }
    DWORD code = 1;
    GetExitCodeProcess(pi.hProcess, &code);
    for (HANDLE f : files) if (f != INVALID_HANDLE_VALUE) CloseHandle(f);
    CloseHandle(reader); CloseHandle(sh.changed);
    CloseHandle(pi.hProcess); CloseHandle(pi.hThread); CloseHandle(rd);
    return idleKill ? 28 : (int)code;
}

typedef DWORD (WINAPI *RmStartSession_t)(DWORD*, DWORD, WCHAR*);
typedef DWORD (WINAPI *RmRegisterResources_t)(DWORD, UINT, LPCWSTR*, UINT, RM_UNIQUE_PROCESS*, UINT, LPCWSTR*);
typedef DWORD (WINAPI *RmGetList_t)(DWORD, UINT*, UINT*, RM_PROCESS_INFO*, DWORD*);
typedef DWORD (WINAPI *RmEndSession_t)(DWORD);

static std::string narrow(const WCHAR* w) {
    char buf[600];
    int n = WideCharToMultiByte(CP_UTF8, 0, w, -1, buf, sizeof(buf), nullptr, nullptr);
    return n > 0 ? std::string(buf) : std::string("?");
}

// "name (pid N, this clock)" for each holder, "" = none found / not known.
std::string simWhoHolds(const std::string& path) {
    static HMODULE rm = LoadLibraryA("rstrtmgr.dll");
    if (!rm) return "restart manager not available";
    auto start = (RmStartSession_t)GetProcAddress(rm, "RmStartSession");
    auto reg   = (RmRegisterResources_t)GetProcAddress(rm, "RmRegisterResources");
    auto list  = (RmGetList_t)GetProcAddress(rm, "RmGetList");
    auto end   = (RmEndSession_t)GetProcAddress(rm, "RmEndSession");
    if (!start || !reg || !list || !end) return "restart manager not available";

    WCHAR wpath[MAX_PATH * 2];
    if (!MultiByteToWideChar(CP_UTF8, 0, path.c_str(), -1, wpath, MAX_PATH * 2)) return "?";
    DWORD session;
    WCHAR key[CCH_RM_SESSION_KEY + 1] = {0};
    if (start(&session, 0, key) != ERROR_SUCCESS) return "no session";
    std::string out;
    LPCWSTR files[] = { wpath };
    if (reg(session, 1, files, 0, nullptr, 0, nullptr) == ERROR_SUCCESS) {
        RM_PROCESS_INFO info[10];
        UINT needed = 0, got = 10;
        DWORD reasons = 0;
        DWORD r = list(session, &needed, &got, info, &reasons);
        if (r == ERROR_SUCCESS || r == ERROR_MORE_DATA) {
            for (UINT i = 0; i < got && i < 10; i++) {
                if (!out.empty()) out += ", ";
                out += narrow(info[i].strAppName) + " (pid " + std::to_string(info[i].Process.dwProcessId) +
                       (info[i].Process.dwProcessId == GetCurrentProcessId() ? ", THIS clock" : "") + ")";
            }
            if (got == 0) out = "no process holds it now";
        } else out = "list failed (" + std::to_string(r) + ")";
    }
    end(session);
    return out;
}

// ── simCrashReport(): where it crashed (2026-11-30) ──────────────────────────────
// A crash used to say only "exception 0xC0000005" (resilience low_memory, 2026-11-30: once in
// ~80 runs, nothing to go on). Now one block in the log: what (access violation: reading or
// writing which address), on which thread, and the stack - each frame as module+offset (enough
// to look it up later in that build's .pdb) and, when the build's .pdb is found (next to the
// program, or where sim/build.py made it: JC_SIM_PDB_DIR), function, file and line. The frames
// are walked with the program's own unwind tables (RtlVirtualUnwind) - no symbols needed for
// that; DbgHelp is loaded only to name them, at run time (no extra library to link).
#include <dbghelp.h>
#include <cstdarg>
#include <cstdio>
#include <cstring>

static thread_local const char* t_simThreadName = nullptr;
void simSetThreadName(const char* name) { t_simThreadName = name; }

typedef DWORD   (WINAPI *SymSetOptions_t)(DWORD);
typedef BOOL    (WINAPI *SymInitialize_t)(HANDLE, PCSTR, BOOL);
typedef BOOL    (WINAPI *SymFromAddr_t)(HANDLE, DWORD64, PDWORD64, PSYMBOL_INFO);
typedef BOOL    (WINAPI *SymGetLineFromAddr64_t)(HANDLE, DWORD64, PDWORD, PIMAGEHLP_LINE64);

static const char* simBaseName(const char* p) {
    const char* s = p;
    for (const char* q = p; *q; q++) if (*q == '\\' || *q == '/') s = q + 1;
    return s;
}

typedef DWORD (WINAPI *SymAddrIncludeInlineTrace_t)(HANDLE, DWORD64);
typedef BOOL  (WINAPI *SymQueryInlineTrace_t)(HANDLE, DWORD64, DWORD, DWORD64, DWORD64, LPDWORD, LPDWORD);
typedef BOOL  (WINAPI *SymFromInlineContext_t)(HANDLE, DWORD64, ULONG, PDWORD64, PSYMBOL_INFO);
typedef BOOL  (WINAPI *SymGetLineFromInlineContext_t)(HANDLE, DWORD64, ULONG, DWORD64, PDWORD, PIMAGEHLP_LINE64);

// The report is put together here and written in one go: the clock's other threads go on
// logging meanwhile, and their lines landed in the middle of it.
static char g_report[24 * 1024];
static size_t g_reportLen = 0;
__attribute__((format(printf, 1, 2))) static void say(const char* fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(g_report + g_reportLen, sizeof(g_report) - g_reportLen, fmt, ap);
    va_end(ap);
    if (n > 0) g_reportLen += (size_t)n < sizeof(g_report) - g_reportLen ? (size_t)n : sizeof(g_report) - 1 - g_reportLen;
}

void simCrashReport(EXCEPTION_POINTERS* e, const char* threadName) {
    g_reportLen = 0;
    const EXCEPTION_RECORD* r = e->ExceptionRecord;
    const char* who = t_simThreadName ? t_simThreadName : threadName ? threadName : "a thread";
    say("[sim] ===== crash report =====\n");
    say("[sim] exception 0x%08lX at %p, thread %lu (%s)\n", r->ExceptionCode, r->ExceptionAddress, GetCurrentThreadId(), who);
    if (r->ExceptionCode == EXCEPTION_ACCESS_VIOLATION && r->NumberParameters >= 2) {
        ULONG_PTR how = r->ExceptionInformation[0];
        say("[sim] access violation: %s address %p\n", how == 0 ? "reading" : how == 1 ? "writing" : "executing",
            (void*)r->ExceptionInformation[1]);
    }
    // The frames first (no symbols needed) - the list stands even if naming them fails.
    const int MAX_FRAMES = 40;
    DWORD64 pcs[MAX_FRAMES];
    int n = 0;
    CONTEXT c = *e->ContextRecord;
    while (n < MAX_FRAMES && c.Rip) {
        DWORD64 pc = c.Rip, imageBase = 0;
        pcs[n++] = pc;
        PRUNTIME_FUNCTION f = RtlLookupFunctionEntry(pc, &imageBase, nullptr);
        if (!f) {   // a leaf function: the return address is on top of the stack
            if (!c.Rsp || IsBadReadPtr((void*)c.Rsp, 8)) break;
            c.Rip = *(DWORD64*)c.Rsp; c.Rsp += 8;
            continue;
        }
        void* handlerData = nullptr; DWORD64 frame = 0;
        RtlVirtualUnwind(UNW_FLAG_NHANDLER, imageBase, pc, f, &c, &handlerData, &frame, nullptr);
    }
    // Naming them: DbgHelp with the program's .pdb - functions inlined into a frame each on a
    // line of their own (an -O1 build inlines a lot: the library code the crash was in, mostly).
    HANDLE proc = GetCurrentProcess();
    SymFromAddr_t fromAddr = nullptr; SymGetLineFromAddr64_t lineFromAddr = nullptr;
    SymAddrIncludeInlineTrace_t inlineCount = nullptr; SymQueryInlineTrace_t inlineQuery = nullptr;
    SymFromInlineContext_t fromInline = nullptr; SymGetLineFromInlineContext_t lineFromInline = nullptr;
    if (HMODULE dh = LoadLibraryA("dbghelp.dll")) {
        auto setOpt = (SymSetOptions_t)GetProcAddress(dh, "SymSetOptions");
        auto init   = (SymInitialize_t)GetProcAddress(dh, "SymInitialize");
        fromAddr       = (SymFromAddr_t)GetProcAddress(dh, "SymFromAddr");
        lineFromAddr   = (SymGetLineFromAddr64_t)GetProcAddress(dh, "SymGetLineFromAddr64");
        inlineCount    = (SymAddrIncludeInlineTrace_t)GetProcAddress(dh, "SymAddrIncludeInlineTrace");
        inlineQuery    = (SymQueryInlineTrace_t)GetProcAddress(dh, "SymQueryInlineTrace");
        fromInline     = (SymFromInlineContext_t)GetProcAddress(dh, "SymFromInlineContext");
        lineFromInline = (SymGetLineFromInlineContext_t)GetProcAddress(dh, "SymGetLineFromInlineContext");
        char path[2 * MAX_PATH + 2] = "";
        GetModuleFileNameA(nullptr, path, MAX_PATH);
        *(char*)simBaseName(path) = 0;   // the program's own folder
#ifdef JC_SIM_PDB_DIR
        strncat(path, ";" JC_SIM_PDB_DIR, sizeof(path) - strlen(path) - 1);
#endif
        if (setOpt) setOpt(SYMOPT_LOAD_LINES | SYMOPT_UNDNAME | SYMOPT_DEFERRED_LOADS | SYMOPT_FAIL_CRITICAL_ERRORS);
        if (!init || !init(proc, path, TRUE)) fromAddr = nullptr, lineFromAddr = nullptr, inlineCount = nullptr;
    }
    const bool inlines = inlineCount && inlineQuery && fromInline && lineFromInline;
    char symBuf[sizeof(SYMBOL_INFO) + 512];
    SYMBOL_INFO* sym = (SYMBOL_INFO*)symBuf;
    auto clearSym = [&] { memset(symBuf, 0, sizeof(symBuf)); sym->SizeOfStruct = sizeof(SYMBOL_INFO); sym->MaxNameLen = 511; };
    for (int i = 0; i < n; i++) {
        DWORD64 pc = pcs[i], at = i ? pc - 1 : pc;   // a return address points past its call
        HMODULE mod = nullptr; char modPath[MAX_PATH] = "?";
        if (GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT, (LPCSTR)pc, &mod))
            GetModuleFileNameA(mod, modPath, MAX_PATH);
        say("[sim]  #%-2d %s+0x%llx", i, simBaseName(modPath), (unsigned long long)(pc - (DWORD64)mod));
        DWORD ctx = 0, frameIdx = 0, inl = inlines ? inlineCount(proc, at) : 0;
        if (inl && inlineQuery(proc, at, 0, at, at, &ctx, &frameIdx)) {
            for (DWORD k = 0; k <= inl; k++) {   // innermost first; the last one is the frame's own function
                DWORD64 disp = 0; DWORD lineDisp = 0;
                IMAGEHLP_LINE64 line; memset(&line, 0, sizeof(line)); line.SizeOfStruct = sizeof(line);
                clearSym();
                bool named = fromInline(proc, at, ctx + k, &disp, sym);
                bool lined = lineFromInline(proc, at, ctx + k, 0, &lineDisp, &line);
                say("%s%s%s", k ? "[sim]      " : "  ", k < inl ? "(inlined) " : "", named ? sym->Name : "?");
                if (lined) say("  %s:%lu", line.FileName, line.LineNumber);
                say("\n");
            }
            continue;
        }
        DWORD64 disp = 0; DWORD lineDisp = 0;
        IMAGEHLP_LINE64 line; memset(&line, 0, sizeof(line)); line.SizeOfStruct = sizeof(line);
        clearSym();
        bool named = fromAddr && fromAddr(proc, at, &disp, sym);
        bool lined = lineFromAddr && lineFromAddr(proc, at, &lineDisp, &line);
        say("  %s", named ? sym->Name : "?");
        if (lined) say("  %s:%lu", line.FileName, line.LineNumber);
        say("\n");
    }
    if (!fromAddr) say("[sim]  (no names: dbghelp or the build's .pdb not found)\n");
    say("[sim] ===== end of crash report =====\n");
    fwrite(g_report, 1, g_reportLen, stderr);
    fflush(stderr);
}

// The screen simulator (jcsim) and test programs: the report, then the crash goes on as before.
static LONG WINAPI simOnCrash(EXCEPTION_POINTERS* e) {
    simCrashReport(e, nullptr);
    return EXCEPTION_CONTINUE_SEARCH;
}
void simInstallCrashReport(const char* threadName) {   // threadName: the calling thread's, in a report
    simSetThreadName(threadName);
    SetUnhandledExceptionFilter(simOnCrash);
}
