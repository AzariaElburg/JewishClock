#pragma once
// ─────────────────────────────────────────────────────────────────────────────
// The internet check's two probes (2026-12-14) - NetHealth.h decides what they mean and says it:
//   pingRound() - an echo request to every INTERNET_PING_ADDRESSES (Config.h) at once, by address: the first
//                 reply that carries this round's id, sequence and random mark back, from an address asked;
//   askName()   - one real question to the network's own name service (an answer from lwIP's memory is no
//                 question asked: said as such, never as "names work").
// Blocking: the download task only (Calendar.cpp's one task - NetHealth::probeInTask()).
// The screen simulator (jcsim) has a stand-in (sim/sim_modules.cpp); the full one compiles this file.
// ─────────────────────────────────────────────────────────────────────────────
#include <stdint.h>

namespace NetProbe {

int         pingAddressCount();
const char* pingAddress(int i);
// The index of the address that answered within waitMs, or -1; `err` = lwIP's reason no request left (0: they left).
int         pingRound(int64_t waitMs, int& err);

enum class Asked : uint8_t { ADDRESS, NONE, FROM_MEMORY, NOT_ASKED };
// `name` asked; NONE = the name service said none, or nothing came within waitMs. `err`: lwIP's reason for
// NOT_ASKED; `tookMs`: how long the answer took.
Asked       askName(const char* name, int64_t waitMs, int& err, int64_t& tookMs);

}  // namespace NetProbe
