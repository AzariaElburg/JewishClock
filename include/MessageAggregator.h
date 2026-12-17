#pragma once

#include <Arduino.h>
#include <vector>
#include "Storage.h"
#include "Calendar.h"
#include "OnScreenElement.h"

class MessageAggregator {
public:
    // TUNABLE: the minutes after a start in which loop()'s showOverlay holds (setup info, the status
    // line every round). Decided by main.cpp - and by the simulator's sim_main.cpp, which kept its own
    // copy until 2026-11-19; one value here since (moved from main.cpp: a second file needed it).
    static constexpr int64_t BOOT_OVERLAY_MS = 3LL * 60 * 1000;

    static void begin(const AppConfig& cfg, const EventList& events);
    static void loop(const AppConfig& cfg, bool showOverlay);

    // Forces the next loop() to push the current content to the display again
    // (new message ID) even if none of it actually changed - e.g. after a
    // live font-spacing change, so the currently-shown text re-measures and
    // re-renders immediately instead of waiting for its content to change.
    static void forceRefresh();

    // Demo (Advanced settings): one pass through samples of every kind of
    // slide, in the configured mode, then back to normal. Safe from any task
    // (only posts a request; loop() acts on it). Not saved.
    static void requestDemo(bool on);
    static bool isDemoActive();

    static const std::vector<OnScreenElement>& getMessageElements();
    static uint32_t                   getCurrentMessageId();
    static uint16_t                   getCurrentColor();

    // Rounds begun since startup (Alternating: batches, Single Scroll: laps) -
    // read only, for tests (the simulator's /state "rounds": "not shown in two
    // whole rounds" instead of a guessed wait).
    static uint32_t                   roundsDone();
    // Slides a round decided on but did not show (read only, for tests: the simulator's /state "slidesSkipped";
    // a count, not a log line, which the log level hides): one whose content ran out before its turn, and the
    // round's first one when it is the slide just shown (a new order: never the same slide twice in a row).
    static uint32_t                   slidesSkipped();
    // For tests (the simulator's /state?armPlan=1): the next round the Alternating mode builds also takes what
    // upcomingRounds(1) says at that very moment - same state, same instant - so a test compares the preview
    // with the real round with nothing between them (2026-11-30: a plan asked even one main-loop pass earlier
    // met the startup minutes' end in between). plannedAtRound(): false until such a round was built.
    static void                       armPlanAtNextRound();
    static bool                       plannedAtRound(uint32_t& round, std::vector<std::vector<OnScreenElement>>& slides);
    // The next n rounds as the clock would show them now (rounds -> slides -> elements): the
    // screen's own round-building code with the settings loop() runs with, nothing changed by
    // asking (tests: sim /state "nextRounds"). Empty before the first loop().
    static std::vector<std::vector<std::vector<OnScreenElement>>> upcomingRounds(int n);

private:
    static void buildElements(const AppConfig& cfg);
};
