#pragma once

#include <Arduino.h>
#include "Config.h"

// =============================================================================
// UpdateMail.h - update emails (2026-11-27, the user): the clock tells its owner by email when it
// installed a new version, or when an update did not work and it went back. Sent by a Google Apps
// Script in the jewishclock.updates Gmail account (utils/mail_script/Code.gs, Config.h UPDATE_MAIL_URL);
// nothing secret in the firmware.
//
// No list anyone keeps: the clock registers itself. Settings > Clock software > Update emails:
//   address + Send code -> the service mails a code there (mailPending) -> the code typed in ->
//   the service confirms the address and gives this clock a key (mailTo, mailKey - in backups too,
//   so a restore after a factory reset keeps it working: the clock's id survives the reset).
//   Change = the same with a new address (the old one is told by the service); Stop = no more.
// The clock's id: random, made once, kept secret in the chip's NVS (clockId()) - the same after every
// restart, update, uploadfs and factory reset, never in a backup.
//
// After an update: Updater queues "installed <version>" (its trial passed, its page files put in
// place) or "failed <version> <back to>" (MAIL_QUEUE_PATH - kept across restarts until sent); sent
// when the clock is online (the service adds the version's What's new from its release on the update
// feed). Retried while the service can't be reached.
// Every request names the clock (its name, the one of its own Wi-Fi): one owner's clocks told apart.
// Once a day (first MAIL_STATUS_FIRST_MS after the start) the clock asks whether its emails still go out.
// The service is believed only with Google's certificate (GoogleRoots.h).
//
// Threads: the web task asks (startCode/confirm/stop), the download task (Calendar.cpp's one task,
// runInTask()) talks to the service, the main loop (loop()) puts results into the settings and saves.
// =============================================================================

namespace UpdateMail {
    String clockId();                  // 16 hex characters; "" if the chip's NVS can't be used

    // Settings (web task). "" = asked (the answer comes in status()); else why not, in the clock's words.
    String startCode(AppConfig& cfg, const String& address);
    String confirm(const AppConfig& cfg, const String& code);
    String stop(AppConfig& cfg);       // no more emails: forgotten here and saved at once, the service told;
                                       // else (not saved) "Not saved: <why>", nothing stopped

    // Updater: an update stayed / went back - one email about it (the newest event replaces an unsent one)
    void   queueInstalled(const String& version);
    void   queueFailed(const String& version, const String& backTo);

    void   loop(AppConfig& cfg);       // main loop
    void   runInTask();                // the download task

    // For /api/status: state = "idle" | "sending" (a code being asked for) | "confirming" | "stopping",
    // message = the last result in the clock's words ("" = nothing to say), ok = it went right.
    struct Status { String state, message; bool ok = true; };
    Status status();

    // For /api/status "mail" "questionPending" (2026-12-22, tests): true while the service is being asked something
    // (a request out, its answer not yet in the settings) or the clock itself is about to ask on its own - its daily
    // question (first MAIL_STATUS_FIRST_MS after a start), a queued update email's retry, a stop or setup-page code
    // waiting to go - and not for the service's wait (it goes the moment that ends) or an offline network (when it
    // is back). A test that arms the service for ITS request - or clicks and expects its click to be the next
    // request - waits for false first; a click met by a request already out is answered "busy", and a request armed
    // for the click meets the clock's own question instead (loop 5 pass 3, update_emails). Not due yet is false:
    // the clock's own question comes later, a day after the last one once answered.
    bool questionPending();

    String addressProblem(const String& address);   // "" = looks like an email address

    // Stopped elsewhere (the user, 2026-11-28): the "Stop these emails" link in one of them, or the
    // service no longer knowing this clock's key (another clock's backup restored here). Learned at the
    // daily question (status) or an update email's answer; the address forgotten here, and said - in
    // Settings until a new address is confirmed, on the screen ("Error - see Settings") until "OK, seen".
    // Kept across restarts (MAIL_STOPPED_PATH).
    // Settings lists it, counts each stop and takes its "OK, seen": Problems.h "mail".
    String stopped();                     // stopped and not put right yet: its words ("" = not stopped)
}
