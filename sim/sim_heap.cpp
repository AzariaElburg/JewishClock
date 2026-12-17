// =============================================================================
// sim_heap.cpp - the full simulator's PSRAM (jcclock): what the clock's code
// puts there (heap_caps_malloc(..., MALLOC_CAP_SPIRAM): pictures, events,
// the calendar JSON) is counted against the clock's 8 MB less what its system
// takes, and refused at SIM_PSRAM_MARGIN of that - a little before the clock
// would run out, so the simulator fails first. Internal RAM: the clock's own
// measured numbers (sim_clock_main.cpp). Fragmentation is not modelled.
// =============================================================================

#include <Arduino.h>
#include <esp_heap_caps.h>
#include <atomic>
#include <mutex>
#include <unordered_map>

// === TUNABLES ===
static const size_t PSRAM_TOTAL_BYTES  = 8u * 1024u * 1024u;
static const size_t PSRAM_SYSTEM_BYTES = 512u * 1024u;   // Wi-Fi/lwIP buffers etc. moved to PSRAM - an estimate
static const double SIM_PSRAM_MARGIN   = 0.90;           // refuse beyond 90% of what's left for the clock's code

static std::mutex g_m;
static std::unordered_map<void*, size_t> g_sizes;
static std::atomic<size_t> g_used{0}, g_peak{0};
static size_t limitBytes() { return (size_t)((PSRAM_TOTAL_BYTES - PSRAM_SYSTEM_BYTES) * SIM_PSRAM_MARGIN); }

size_t sim_psram_used() { return g_used; }

// As ESP-IDF's heap_caps_* (esp_heap_caps.h; 2026-11-30 - the stand-in's realloc failed where the
// real one can't, and the clock crashed only in the simulator, see heap_caps_realloc):
//  - malloc(0) gives NULL; calloc refuses a count x size that overflows;
//  - realloc(p, 0) frees p and gives NULL; realloc to a smaller size never fails - the block is
//    trimmed in place (TLSF), so code may rely on it (ArduinoJson does: "realloc to smaller can't
//    fail", MemoryPoolList::shrinkToFit, StringBuilder::save);
//  - realloc to a larger size: a new block while the old one is still held (in-place growth into a
//    free neighbour is not modelled - the simulator runs out a little earlier, as SIM_PSRAM_MARGIN).
void* heap_caps_malloc(size_t n, uint32_t caps) {
    if (n == 0) return nullptr;
    if (!(caps & MALLOC_CAP_SPIRAM)) return std::malloc(n);
    std::lock_guard<std::mutex> lk(g_m);
    if (g_used + n > limitBytes()) return nullptr;   // out of PSRAM
    void* p = std::malloc(n);
    if (p) { g_sizes[p] = n; g_used += n; if (g_used > g_peak) g_peak = g_used.load(); }
    return p;
}
void* heap_caps_calloc(size_t n, size_t s, uint32_t caps) {
    size_t bytes;
    if (__builtin_mul_overflow(n, s, &bytes)) return nullptr;
    void* p = heap_caps_malloc(bytes, caps);
    if (p) memset(p, 0, bytes);
    return p;
}
void heap_caps_free(void* p) {
    if (!p) return;
    {
        std::lock_guard<std::mutex> lk(g_m);
        auto it = g_sizes.find(p);
        if (it != g_sizes.end()) { g_used -= it->second; g_sizes.erase(it); }
    }
    std::free(p);
}
void* heap_caps_realloc(void* p, size_t n, uint32_t caps) {
    if (!p) return heap_caps_malloc(n, caps);
    if (n == 0) { heap_caps_free(p); return nullptr; }
    size_t old = 0;
    {
        std::lock_guard<std::mutex> lk(g_m);
        auto it = g_sizes.find(p);
        if (it == g_sizes.end()) return std::realloc(p, n);
        old = it->second;
        if (n <= old && (caps & MALLOC_CAP_SPIRAM)) {   // smaller, same memory: trimmed in place, never fails
            it->second = n;
            g_used -= old - n;
            return p;
        }
    }
    void* q = heap_caps_malloc(n, caps);
    if (!q) return nullptr;
    memcpy(q, p, old < n ? old : n);
    heap_caps_free(p);
    return q;
}
size_t heap_caps_get_total_size(uint32_t caps) { return caps & MALLOC_CAP_SPIRAM ? PSRAM_TOTAL_BYTES : 320u * 1024u; }
size_t heap_caps_get_free_size(uint32_t caps) {
    if (!(caps & MALLOC_CAP_SPIRAM)) return ESP.getFreeHeap();
    size_t lim = limitBytes();
    return g_used >= lim ? 0 : lim - g_used;
}
size_t heap_caps_get_largest_free_block(uint32_t caps) { return caps & MALLOC_CAP_SPIRAM ? heap_caps_get_free_size(caps) : ESP.getMaxAllocHeap(); }
size_t heap_caps_get_minimum_free_size(uint32_t caps) { return caps & MALLOC_CAP_SPIRAM ? limitBytes() - g_peak : ESP.getMinFreeHeap(); }
uint32_t EspClass::getFreePsram() { return (uint32_t)heap_caps_get_free_size(MALLOC_CAP_SPIRAM); }

// Tests (2026-11-18, control /psram-hog): PSRAM taken until `freePct` % of it is left free, as the
// clock's code counts it (free / total) - what the low-memory refusals look at; < 0 gives it back.
static void* g_hog = nullptr;
void sim_psram_hog(double freePct) {
    if (g_hog) { heap_caps_free(g_hog); g_hog = nullptr; }
    if (freePct < 0) return;
    size_t want = (size_t)(PSRAM_TOTAL_BYTES * freePct / 100.0), free = heap_caps_get_free_size(MALLOC_CAP_SPIRAM);
    if (free > want) g_hog = heap_caps_malloc(free - want, MALLOC_CAP_SPIRAM);
}
