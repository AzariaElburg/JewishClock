# JewishClock — notes for editors (human or AI)

**`include/Config.h` is the single source of truth for all pin assignments.**
The full physical wiring (connector by connector, backlight MOSFET circuit,
sensor module pins) is `docs/hardware/ESP32_S3_Clock_Master_Wiring_Matrix_Pinout.docx`.

**Folders (2026-10-17): `Data/` = everything that goes onto the clock** (web
page, images, the Excel tools the clock serves for download). Everything
else stays on the PC: `utils/` (PC-side scripts, e.g. image generators),
`assets/images/` (source art), `docs/hardware/` (wiring, datasheet). Never
keep a second copy of a `Data/` file elsewhere - the copies drift apart.

**Generated files live outside the project folder (2026-10-30):** the folder
is backed up by OneDrive, so builds, the simulator's test files (1+ GB),
update packages and the Python tools (pyserial etc.) go to **`C:\pio3\jc_clean\`**
- `utils/local_dirs.py` (and `pioarduino.ini` `build_dir`/`libdeps_dir`).
All of it can be rebuilt; never point a build back into the project folder.

**Clean copy (2026-10-30):** this project is the complete private one and is
never scrubbed. `JewishClock_clean` (next to it) gets snapshots without
private details: `python utils/clean/snapshot.py [--commit MSGFILE]` copies the
committed files, swaps settings/events for blank samples and real network
names/passwords for placeholders, then refuses if `utils/clean/check.py`
finds anything (rules + fingerprints of the live private values; hooks there
check every commit too). `utils/clean/` exists only here. A new kind of private
detail the check misses: add a rule or `check.py --add`, not a one-off edit.
The clock's own Wi-Fi password is a setting, made once per clock (the user,
2026-11-14): none in the settings yet -> AP_PASSWORD_DEFAULT if the build has one,
else random - written there, fixed from then on (WiFiManager::apPassword()). The
project's is "" too since 2.2.1 (2026-11-27): 2.2.0 still had the family's (their printed
start guide), so their clock copied it into its settings - 2.2.1 may only be installed on a clock
that ran 2.2.0 first. The password stays a privacy-check fingerprint (`check.py --add`). A factory
reset makes a new one (shown on the screen; the printed guide's no longer holds then).
Test: drill `ap_own_password`.

**Simulator-only secrets - never in the firmware, never public (the user, 2026-11-28: "we cannot
overprotect this").** The private simulator's control port has `/secrets` (the Wi-Fi passwords
unscrambled, for web_ui put_back) in its own file `sim/sim_secrets.inc`, included only if present.
Guards, all in `scripts/secret_guard.py` (one list): every build stops on a `decryptPassword()` call in
src/include/lib outside Storage or any trace of that file there; after every firmware build firmware.bin
is searched for its marker and route (deleted + build stopped); make_update_package.py checks the bytes
it packs again; the USB rescue tool's simulator builds leave it out (`build_clock.py --rescue`) and are
checked when built and when packed; the clean snapshot leaves the file out and check.py refuses it, or any
`decryptPassword()` outside Storage, with no --allow. `sim/test_secret_guards.py` (display group) plants
each and proves the guard trips. Anything new that hands out a secret in the simulator: in that file,
nowhere else - and add its trace to secret_guard.py. Never weaken a guard to get a build through.

**Where constants go (decided 2026-10-16):** a hardware fact, or the default
of a setting saved in config.json, goes in `Config.h`. Anything else (retry
intervals, timeouts, thresholds) goes at the top of the one `.cpp` that uses
it, under `// === TUNABLES ===`, with its unit in its name, and moves to a
header only when a second file needs it. **Anything outside that file that
depends on the value (a test, the page, a script) asks the clock for it -
never its own copy, hard-coded or "soft-coded"** (the user, 2026-11-19): the file marks it
`TUNABLE_SHARED(NAME)` (include/Tunables.h) and the clock serves it at `GET /api/tunables`
(jcsim: `--tunables`; tests: `sim/clock_facts.py`). The screen's system messages are one list,
`include/Texts.h` (the screen code uses them by name), served at `GET /api/texts` (jcsim
`--texts`): a test asks for a situation's words (`clock_facts.screen_text()`), and a situation not
listed is a failed check saying so (the user, 2026-11-20 - "somewhere in the code" missed the right
words in the wrong place). **Every text the clock shows, sends or logs is on it, and every choice of
a number is a named value** (the user, 2026-12-05: 473 inline texts moved, 323 names made readable) - never
typed in place in new or edited code; left in place only what C++ or the data needs written out
(static_assert, certificates, HTML markup, lang.cpp's language table, glued texts). **Names say what the
text says, group word first** (`screenNoInternet`, `answerEventNotFound`, `logUpdateUploadStarted`) - plain
words, no abbreviations or jargon: a reader never looks one up. A name says the situation, not the exact
wording: rewording a text keeps its name (the user, 2026-12-12 - "Hebcal" -> "the online Hebrew calendar
service" stays `answerCalendarCauseHebcal`). Versions before then list the old names:
`sim/text_names_before_rename.json` (clock_facts falls back to it). Texts.h has three groups: SCREEN, ANSWER (web answers, `{}` filled by
`Texts::fill`) and LOG (printf formats: `DiagnosticLog::record` or `CLOCK_LOGF` - `CLOCK_LOG` takes
only a literal). Tests: `W().has(name, text, *fill)` (sim/clock_facts.py ClockWords). The page's own
messages: `PAGE_TEXTS` + `pt()` at the top of Data/index.html, tests `PW()` (web_ui.py, read from the
page). `scripts/check_rules.py` stops every build on a test literal copying either list (a deliberate
copy, e.g. a tool for an older clock: comment `copy-ok: <why>`); since 2026-12-05 also any text of the
clock's code NOT on the list (what the compliance run would scramble - the user: catch it when writing,
the run is only the safety net): move it to Texts.h and ask. The compliance run - `sim/scrambled_build.py` builds with every message letter-shifted (exceptions:
`sim/scramble_keep.txt`) and the full run must still pass. Its twin for numbers (2026-11-20):
`sim/nudged_build.py` - every TUNABLE_SHARED x5/4 or x4/5 (counts/days/hours +-1) and our own
LIMITS moved, by the run's seed (facts of hardware/standards never; rules and pairs in the script) -
the full run must pass there too. The pages never act on the clock's words: status codes and
headers (`apiSend()` in index.html; X-Update-Version / X-Update-Refused / X-Clock-Restarts). A value is described only where
it's defined; anywhere else, point to it. **To list every tunable: search
the code for `TUNABLES`.**

**Limits are defined once, across languages too (2026-11-07):** what a
setting or an event may be is in Config.h's LIMITS; the clock enforces it
(`Storage::clampConfig()`, events on save/import) and the page and the tests
ask `GET /api/limits` - never copy a clock number into index.html or a test
(`data-limit="key"` on a slider/box). Relations go in `static_assert`s. Every
limit, what depends on it and what 10x / 1/10 would do: **`docs/limits.md`**
- update it with any new limit. (A 32 KB copy in four places and a reserve
that silently assumed a small log were found when the log grew.)

**Who may use the pages: Access.h (the user, 2026-11-28).** Two settings, both off by default: a page
password (the clock's own Wi-Fi one, or its own - a PBKDF2 hash only) for EVERY page and request, and a
code shown on the clock's screen for the actions that hand out or replace everything (backup, restore,
reset, update upload, update key, Excel import, the clock's Wi-Fi password, these settings). **Every route
is registered through `WebUI::route(need, ...)` / `WebUI::notFound()`** - check_rules.py stops a build with
`->on(` / `onNotFound(` / `serveStatic(` anywhere else; uploads are checked per piece (the library hands
them over before any handler or middleware runs - its middleware would have let a refused upload write).
A new route: pick its Need (Open = the login page's own requests only). Refusal = 401 + `X-Access:
login | screen-code`; the pages act on that (index.html's fetch wrapper, update.html, the built-in pages).
Forgot the password: a screen code turns it off. Logins: a cookie signed with a key in the chip's NVS,
void when the password changes. Test: web_ui `page_access` (every registered route, both networks, path
and method tricks, forged cookies, guessing, uploads, recovery, the screen code on the page).

**Saves: room first, events by Excel only (the user, 2026-11-18).** Every request that saves (settings,
places, events, keys...) asks `refusedForRoom()` (WebUI.cpp) first: no room -> 507 "Not saved: the
clock's storage is full", the page shows it - never "Saved" and lost later. A new saving route: the
same call. `/api/restore` takes settings only (events in it: refused) - events come in through the
Excel import alone (row checks, Undo, pictures). Test: resilience `flash_full`, web_ui `limits`.
**A failed save says why, and is never dropped or written over** (the user, 2026-12-02: "the reason as
detected, not hard-coded storage full"): FileTools' writers hand back the reason (`String* why`); a save
someone waits on answers "Not saved: <why>" - a setting asked for on its own is put back
(`Storage::saveOrPutBack()`); a settings save nobody waits on is retried (CFG_RETRY_FIRST_MS doubling) and
said in Settings + "Error - see Settings". A settings/events/bin file the clock can't read is moved to
`/unreadable/` (`FileTools::setAside()`), never written over, and no picture is deleted while one is kept.
The flash not mounting: tried twice, then erased - logged (`Storage::mountNote()`). Tests: resilience
`corrupt_files`, `flash_full`, `mount`; web_ui `storage_problems`.

**Every action gets its answer (the user, 2026-12-12).** Before any restart the clock makes (factory reset,
scheduled restart) requests under way finish and their answers leave (WebUI.cpp `letAnswersLeave()`). The page gives
up on an action's answer after ACTION_ANSWER_MAX_MS and says so plainly (index.html `sendTimed()` / `unreached()`).
Work the clock goes on doing after answering (a download, a network move) shows "...ing" until the clock's status
reports it done or why not (`untilReported()`; calendar: `Calendar::downloadResult()`, Connect:
`WiFiManager::connectResult()` - ask numbers) - never left at "...ing", never a timer. Every way such work can end
is tested, each with its reason (the user: not only "...ing" then done). Messages go after MESSAGE_SHOW_MS or a click. web_ui judges where EVERY message stood
(TOAST_WATCH_JS, at each harvest) - not samples; tests never erase a message (the page counts them, `data-shown`).
Tests: resilience `reset_during_saves` / `reset_during_settings` (no save left hanging), web_ui event_editor
(a save with no answer), advanced / calendar_view / wifi ("...ing" to done or to each failure), resilience
`ntp_blocked_at_start` (no time yet).

**Texts taken in: one list (2026-11-13).** Every text the clock reads - a settings
change, an event, an import, a backup, its own config.json/events.json (an older
version's or edited by hand) - is checked by `Storage::configTextProblems()` /
`eventProblems()` against its limit (Config.h LIMITS, else its field). Typed or
imported: refused, every problem said. Already in the clock's files: kept as far as
the field holds and said in Settings (`/api/config` `textNotes`) until that text is changed - across
restarts too (`/text_notes.json`, 2026-11-15: the next save wrote the shortened text back and the
note was gone after a restart; a restore replaces them, factory reset removes them). A new text field
goes into that list; copies use `StringTools::utf8Copy` (whole letters), never
strlcpy/strncpy. Never assume a file holds only what our code wrote.
**Odd input found by `web_ui` sections `odd_input` and `phone` (2026-12-21, the user: one family, reasonable - a
1000-letter name, not thousands of events):** (1) a clock name with no English letter or digit is refused
(`answerClockNameNeedsEnglishLetterOrDigit`, typed, imported or restored); (2) a restored settings file whose value is of
the wrong kind (number / true-false / text) is refused naming each setting (`Storage::configKindProblems()`, kinds from
`configToDoc()` - the one writer of the settings file); (3) the city search has its own limits (`PLACE_SEARCH_MIN_LETTERS`,
`PLACE_SEARCH_MAX_BYTES`, `/api/limits` `textBytes.placeSearch`, letters counted - not bytes); (4) an Excel file cut off inside
a sheet is refused with its reason (`xmlDoc` throws on a parse error); (5) **a C++ name written inside a raw string
(`R"(...)"`) is text, not a value** - the setup page showed `Texts::answerSetup...` as its hint for three releases;
`scripts/check_rules.py` rule 1h stops a build on `Texts::` inside a raw string; such a page is filled with
`html.replace("<<NAME>>", StringTools::htmlAttr(Texts::...))`. Phone size (390 px): no sideways scroll, buttons whole, long
event names shrink with an ellipsis; small tap targets are listed, not failed.

## Project Overview

One-off gift, not a published product: a single clock for the author's
parents, replacing one over 35 years old (also a gift from the author).
The old clock: analog face, wooden case, with a slit below housing a
monochrome LCD matrix display, 4 buttons, and a microcontroller — hi-tech
for its era — showing Hebrew dates, holidays, personal events, candle
lighting. **Trigger for this project**: the old microcontroller's built-in
date tables ran out at the end of 2025. This rebuild uses an ESP32-S3 +
NV3041A display + BH1750 light sensor + PWM backlight, pulling live data
(Hebcal, NTP, IP geolocation) instead of baked-in tables — so it doesn't
expire again.

Scope grew well past a like-for-like replacement ("if we're doing A, why
not B/C/X/Y/Z") — the Web UI, auto-dimming, image/animation support, and
most networking-reliability work exist because of that, not the original
clock's requirements.

**Keep this file current.** Code wins if this disagrees with it. First
*edit* an entry to stay aligned with reality; only *prune* it once it's no
longer relevant at all. Add an entry when something would've saved real
time or prevented a mistake, and isn't obvious from the code itself. Keep
entries short and dated, pointing at real evidence (file/line) over
re-telling the story.

## Build & Flash

- `pio run -c pioarduino.ini -t upload` — firmware (`src/`, `include/`).
- `pio run -c pioarduino.ini -t uploadfs` — filesystem (`Data/`), as a **separate, full-replace**
  image. This includes `Data/config.json`/`events.json` — if those local
  files are stale, this **overwrites the device's live settings and
  personal events**. Flashing one target never updates the other. This also
  wipes the log (`/log/`, see below) — **mandatory** sequence, every
  time, no exceptions (scripted: `python utils/sync_from_device.py pre`,
  uploadfs, `python utils/sync_from_device.py post`):
  1. `POST /api/debug/diagnostic-log/note` body `msg=Data flashing initiated`
  2. `GET /api/debug/diagnostic-log` → save as `Data/log/diagnostic_log.txt` (rides
     along in the new image instead of being lost)
  2a. The hourly health record (2026-12-21, `include/HealthRecord.h`, `docs/health_record.md`): `GET /api/debug/health`
     and `?part=old` → `Data/log/health_record.txt` / `.old.txt` (an older clock answers with the page: left out;
     `utils/health_file.py` says whether an answer is the record). A tab-separated table, the column names its first line
     (only the clock's code names them); the last 30 days, one clean-up a day at 04:23, never above 400 KB; `.old` = the
     file as it was when the columns changed. Read on a visit by `utils/parents_visit.py` (`health_record*.txt` beside the log).
  2b. `GET /api/backup` → write its `config` and `events` into
     `Data/config.json` / `Data/events.json`, so settings and events changed
     through the UI survive the upload. Abort if it doesn't parse or looks
     wrong (e.g. no `wifiSSID`); never upload stale local copies over live data.
     Write them compact, one line, like the committed files - pretty-printed
     JSON turns a value-only sync into a whole-file diff.
  2c. Event pictures (2026-10-21): empty `Data/images/`, then for each entry
     of `GET /api/images/list` save `GET /api/images/get?id=<id>` as
     `Data/images/<id>.bmp`. Gitignored, never in update packages; their
     backup is the Excel export (index.html). See `include/ImageLibrary.h`.
     Same for the clock's own pictures the family replaced: empty
     `Data/custom/`, then each `custom` entry of `GET /api/builtin/list`
     -> `GET /api/builtin/get?which=custom&name=<name>` as `Data/custom/<name>.bmp`.
  3. `pio run -c pioarduino.ini -t uploadfs`
  4. Wait for the device to reboot and reconnect
  5. `POST /api/debug/diagnostic-log/note` body `msg=Data flash complete`
- **The page files go to the clock gzipped** (2026-11-04, `utils/web_files.py`):
  Data/ keeps them plain; uploadfs builds from `C:\pio3\jc_clean\fs` (staged by
  `scripts/stage_fs.py`), update packages take the same files. Page ready
  1.1 s -> 0.57 s, repeat visits 0.25 s (304). A new browser-only file:
  add it to `web_files.GZIP` and serve it with `sendWebFile()` (WebUI.cpp) -
  **not** the library's `send(LittleFS, path)`: its 304 queues the headers
  without sending them, they leave 40-580 ms later at lwIP's next flush.
- **Fastest route here is USB** (measured 2026-11-04): firmware writes in
  ~18 s (921600), uploadfs ~35 s in all. Wi-Fi (weak signal at the desk, -86 dBm)
  adds the 60 s trial and can't send data without firmware. `upload_speed`
  921600 (CP2102 on COM5; default 460800) halves the firmware write;
  uploadfs gains nothing - erasing/writing its 4 MB of flash takes ~18 s at
  any speed (only ~220 KB cross the cable, compressed).
- **Over Wi-Fi - how the parents' clock gets updates (emailed to them):**
  `pio run -c pioarduino.ini` (check [SUCCESS]), then `python utils/make_update_package.py` ->
  `C:\pio3\jc_clean\dist\JewishClock-update-<version>.jcupdate`: firmware + all `Data/` web
  files, never config/events/log. Installed from the settings page:
  Firmware Update -> choose file -> Update (`curl -F "firmware=@<file>"
  http://<clock>/update` does the same). New firmware runs **on trial**: it
  must join Wi-Fi within 5 min and stay up 60 s, else the clock returns to
  the previous firmware by itself; the package's web files are installed
  only after the trial passes (and discarded on rollback), so firmware and
  page always match. The clock stores only the web files that changed, and
  on install removes every file the version doesn't list, except its own
  data (`isClockDataPath()` in Config.h - add any new file the firmware
  writes there, or the next update deletes it). Design and format: `include/Updater.h`. If the web page
  itself is ever broken: `http://<clock>/update-safe` (built into firmware).
  **Signed (2026-11-14):** make_update_package.py signs every package (ECDSA P-256,
  OpenSSL from Git for Windows) with the private key `%USERPROFILE%\.jewishclock\update_signing_key.pem` (never in git/OneDrive; `utils/update_key.py`); the firmware
  installs only packages its public key (`include/UpdateKey.h`) confirms - from a file
  or GitHub - and no plain .bin. The signature sits after JCEND!, so 2.1.2 (no check)
  still takes the first signed package. Firmware is made the one to start only after
  the check (UpdateSignature.h; the simulator checks with Windows' CNG).
  **From the internet (2026-11-14, OnlineUpdate.h):** the clock asks the latest release of
  the public repo (Config.h UPDATE_FEED_REPO - named only there; the manual links it via /api/tunables) daily; a newer version
  (tag vX.Y.Z > its own) installs at night when "at night by themselves" is on (2026-12-17, the user: at a moment
  drawn each night around 03:30 the feed is asked once more - its answer installed, else the day's find, else
  nothing; no second ask; OnlineUpdate.cpp AUTO_INSTALL_*; the whole night from the family's version, two
  releases in a row, each on its own feed: web_ui `family_night`), or with
  Install in Settings - the same Updater, signature and trial. The network part runs on
  Calendar.cpp's one download task (OnlineUpdate::runInTask()). Releases there get the
  .jcupdate as an asset (github_release.py - refused while the firmware still has a
  compiled-in AP password: the public feed must never carry the family's). Test: web_ui `online_update`
  **One public repository (the user, 2026-12-03):** the feed is the clean copy `JewishClock` itself since
  2.2.2 - its release page = sources, build kit, simulator, the package, whats-new.txt, the rescue tool.
  Until 2.2.1 clocks asked the separate `JewishClock-Updates`. The bridge: `github_release.py 2.2.2
  --bridge` puts 2.2.2 (already asking the clean copy) on the old feed only (+ the private page, the
  clean tag); the same evening 2.2.3 (2026-12-17, the user: the family's clock takes 2.2.2 at 03:00 from
  the old feed and 2.2.3 around 03:30 from the clean copy), normally - never on the old feed. Done 2026-12-18
  (the family's clock took both that night, then 2.2.4 by file): the old feed is private now and Code.gs no longer asks
  it; it is deleted much later (the user) - then remove OLD_FEED_REPO (github_release.py).
  (a feed stand-in on the PC; config `updateFeed`, not on the page).
  **Only a package completely there** (2026-11-15): the clock takes a release only if published (not
  draft/pre-release), its package GitHub-state "uploaded" with a size, and the download exactly that
  size; github_release.py makes the release a draft, uploads, reads the package back byte for byte,
  then publishes. No update key = nothing installed, like a wrong key (2026-11-17: Clear and
  "accepted without validation" removed; a missing/broken key is rewritten by the firmware at its
  start); a new signing key reaches a clock by Settings' "Paste a key", which replaces the old one
  (the key is on every feed release page; `update_key.py public`). GitHub's 404 for releases/latest = no release yet OR no
  repository: the clock then asks the repository itself and says which. The phone test with the
  family (the user, 2026-11-15): the one emailed version has 5-minute checks and install-at-once in its
  own commit (OnlineUpdate.cpp TUNABLES); the version after it, from the feed, sets them back - no
  switch kept in the code. Its log: Settings > Advanced > Log level Debug for a day.
  **The feed is monitored daily** (2026-11-15): `.github/workflows/update-feed-monitor.yml` runs
  `utils/check_feed.py` (repository there + public, latest release complete, package signed with the
  clocks' key); a failed run is emailed by GitHub. In this private repo only (not the feed's own -
  a deleted repo would take its monitor along; not in the clean copy). Scheduled workflows run from
  the default branch only: it starts when a release moves main. Test: `sim/test_check_feed.py`.
  **Hebcal is compared weekly too** (2026-11-18, `.github/workflows/hebcal-reference-monitor.yml`):
  `sim/make_hebcal_reference.py --check` (~70 s) asks Hebcal what `sim/hebcal_reference.json` holds
  and fails, emailed, if an answer changed - then judge it, refresh, rerun the own-calculations test.
  Both monitors write their problem as an error note (`::error::`), which GitHub's email shows.
  Problems the clock finds by itself ("Error - see Settings" on its screen) each get "OK, seen" in
  Settings; the line goes when every one is seen or put right. **One place: `include/Problems.h`**
  (the user's design, 2026-12-06): a module only says present() / happened() / gone(); the record counts
  occurrences (first, last, each reason), a problem put right unseen stays listed until "OK, seen", and
  "OK, seen" names the record's tag - one that happened since the page showed it is refused (409).
  A new problem: a Kind there, never its own seen flag. Tests: web_ui online_update(_download),
  storage_problems; resilience corrupt_files, flash_full.
  Tested 2026-10-17: good update, crash at startup, no Wi-Fi - all correct.
  **Update emails** (2.3.0, 2026-11-28, `include/UpdateMail.h`): the owner is emailed when an update
  stayed (its What's new: read by the script from the feed release's `whats-new.txt`, which
  github_release.py makes from the tag's Data/whats_new.html - never sent by the clock, 2026-11-28)
  or went back. Sent by a Google Apps Script in the jewishclock.updates Gmail account
  (`utils/mail_script/Code.gs`, Config.h UPDATE_MAIL_URL; redeploy = Manage deployments > pencil >
  New version - the address stays). Each clock registers itself (address + emailed code; its id random
  and secret, in the chip's NVS - `UpdateMail::clockId()`, kept by a factory reset, never in a backup;
  links carry neither id nor key) - no lists. Code emails carry "Never email this address again"
  (blocks the mailbox, with Undo); the script's daily trigger (`daily()`, made by `authorize()`) emails
  the owner of a clock silent 3 days, again when back, warns a week before 90 days, then ends it. The failure email is sent by the version the clock went back to: only
  from 2.3.0 on. Test clocks never reach the real script (`sim_ports.NO_MAIL`); tests use
  `sim/mail_stand_in.py` (the script's protocol and limits, read from Code.gs). The family's address
  is only ever typed on their clock - never in a file that ships.
  **Never let HTTPClient follow a POST's redirect** (2026-12-18): it keeps the POST's Content-Length on the
  GET, and Google answers that 400 - no clock's email request ever worked until 2.2.4 (the stand-ins followed
  cleanly and passed). UpdateMail.cpp post() takes Google's 302 and asks its address itself; the simulator's
  HTTPClient POST and sim/mail_stand_in.py now behave as the library and Google do.
  2026-11-28 (the user): the clock asks daily whether its emails still go out ("status"); stopped by an
  email's link (a page with a button - scanners open links) = said in Settings + "Error - see Settings";
  every stop is emailed to the address; requests carry the clock's name; the service is believed only
  with Google's roots (`include/GoogleRoots.h`, valid to 2036). Script functions a page could call end
  in "_" (google.script.run reaches every other top-level one). Every server's "wait" gets a margin:
  `NetHealth::waitUntilMs()`. Two clocks may not share a name (their own Wi-Fi's):
  `WiFiManager::nameProblem()` / `nameTwin()`.
  **The clock's own question is a marker too** (2026-12-22, loop 5 pass 3 `update_emails`): `/api/status` `mail.questionPending`
  (`UpdateMail::questionPending()`) = a request to the service is out, or the clock is about to ask on its own (daily question,
  queued email's retry, stop / setup-page code waiting) - also while the service's wait or the network defers it. A test that
  arms the stand-in for ITS request, or expects its click to be the next one, first waits for false (web_ui `quiet_service()`),
  and after each start waits for the clock's own first question to have been asked and answered (`own_question_answered()`);
  `MailStandIn.delay_s` holds a kind of question as a loaded PC does, so the section checks the marker true while it is out.
- Library versions in `pioarduino.ini` are exact on purpose; upgrade one
  deliberately and test it on the clock, never via a `^` range. After adding,
  removing or upgrading a library (or the framework, font, an online service):
  `python utils/make_licenses.py` (2026-10-31; see THIRD_PARTY_LICENSES/README.md).
- **Every release:** `python utils/make_source_bundle.py --kit` (2026-11-04) ->
  `C:\pio3\jc_clean\dist\sources\<version>\`: the exact source of every library and
  the Arduino core (`sources-*.zip`, ~60 MB - what the LGPL parts require) and
  a build kit (compiler, ESP-IDF libs for the S3, platform, Python wheels;
  ~635 MB in parts under GitHub's 2 GB per file) - attach them to the GitHub
  release, so the source can be handed over even if its authors drop it.
  Kit tested 2026-11-05 (empty folders, downloads blocked by a dead proxy,
  Python 3.12): builds. What it took: the platform fills its own Python
  environment (`penv`) online on every build and installs packages it
  doesn't even use (installer, gdb, PIO Home) - the kit carries all of
  `C:\pio3\packages`, pinned wheels of both environments, `kit_setup.py`,
  and builds with `PLATFORMIO_OFFLINE=1`. Steps: BUILD-KIT-<version>.txt.
- **Which version's data a version reads** (2026-11-15, `include/VersionRule.h` - one rule for
  updates, backup restores and Excel imports): its own major's (not newer) and the previous
  major's. Every Excel export names its version (a workbook defined name); JSON backups always did.
  Files without one (Excel before 2.2.0) are refused since 2.2.2 (the user, 2026-11-15: at the second
  release after the first that stamps; the switch and its code removed 2026-12-03, none kept). Tests
  that post an import name the clock's version, as the page does (`api_post()` in web_ui/resilience).
- **Update steps are Info lines** (2026-12-18): the feed asked, what it offered, the night's moment, a download's
  start/answer/end - the family's night install (2.2.1 -> 2.2.2 -> 2.2.3, 2026-12-18) was read from them. The
  phone test's debug-by-itself (`Logging::Focus`, `Updater::debugFocus()`) is gone since that night install.
- **Every release gets its clean equivalent** (the user, 2026-11-09: part of a
  tagged release, always): `python utils/clean/snapshot.py --ref v<a.b.c>
  --commit MSGFILE --tag v<a.b.c>` - exactly the tag's files, scrubbed, committed
  and tagged in `JewishClock_clean`. A hit on a line read and judged harmless
  (a test's made-up network): `check.py --allow-line FILE N`.
- **GitHub** (2026-11-09): this project = private repo `JewishClock-Private`
  (remote origin), the clean copy = `JewishClock` (private for now). **Every
  commit is pushed right away** (`git push origin ai-assisted`); `main` = released
  versions only. **Last release step**, after the clean snapshot:
  `python utils/github_release.py <a.b.c>` - moves main to the tag, pushes both
  repos, makes both release pages (the family's package + PDFs here, sources +
  build kit on the clean copy); safe to repeat. Sign-in: Git Credential Manager,
  stored once. My shell sets GCM_INTERACTIVE=never and GIT_TERMINAL_PROMPT=0 - a
  new sign-in needs a separate window with both removed.
- **The manuals ship with the firmware** (2026-11-04): `Data/start.html`
  (one A4 page English + one Hebrew, Hebrew in Hebrew but the UI's English
  names) and `Data/manual.html` (English), linked in Settings > Clock
  software, in every update package. **Change a user-visible behavior or
  label -> update them in the same commit.** **What's new ships too**
  (2026-11-27, the user): `Data/whats_new.html`, newest version on top, linked
  next to Manual; `utils/make_whats_new.py --version X` prints the versions after
  the family's from the tag - the text is only in that page. A user-visible change:
  a line in its top section, same commit. The install guide's screenshots use
  made-up settings and events (manual_shots.py SAMPLE_CONFIG), never the family's. Each ends with "For clock
  software version ...", fixed in the file (2026-11-05, the user: the paper
  describes one firmware state, never changes by how it's viewed). **manual.html copies nothing from the
  clock** (the user, 2026-11-22; written 2026-11-26 in the skim style of the 2.1.2 printed manual; printed for a release by `utils/make_manual.py`): its pictures
  (inline, between `<!-- shot:NAME -->` marks - the clock serves no other files) are made by
  `python utils/manual_shots.py` from the working page on a simulated clock with made-up data (rerun after a
  page change; `--check` only checks); that run also checks every `<span class="ui">` name against the page's words,
  that the clock's screen texts shown in it (`data-text`, filled from `/api/texts` when viewed; the words inside
  are a fallback, compared) and numbers (`data-tunable` -> `/api/tunables`, the Wi-Fi address `data-apaddr`)
  exist, and that no "N days/minutes" is typed by hand. A new number or screen text in the manual: through
  those marks. Run it before stamping. After
  editing them, build, then `python utils/stamp_docs.py` (that build's
  version) and commit; for a release `stamp_docs.py 2.1.0` before the tag. The printed start guide gets the
  clock's Wi-Fi password only at print time (`start.html?ap=..&pw=..`, a
  local PDF) - never in the file, which goes to GitHub.
- **USB rescue tool** (2026-12-03, `utils/rescue/`): for when the clock's page can't be reached - one
  .exe for the family's laptop reads the clock over USB, read-only (esptool), keeps the raw data partition
  and every file (unreadable/ too), finds the running version (otadata + the firmware's `JCVER=` marker)
  and makes the Excel backup by running that version's simulator (offline: world "blocked" http, time from
  the PC via sim/time_relay.py) on a copy of the files - the page's own export, no second xlsx writer. One
  tool, several versions (the user: a backup newer than the clock is refused, so the matching version):
  every release of the newest major after 2.2.1 (2.2.1 and older: not covered); an older major's clock
  uses its own release's tool. **Every release after 2.2.1:** at the tag `python sim/build_clock.py --rescue`
  (no sim_secrets.inc, no debug info, stripped, source folders mapped to short names), then
  `python utils/rescue/make_rescue_tool.py` (`--work`: the work build too, before such a release exists).
  **No full path and no user name in anything it carries** (the user, 2026-12-03 - "any user on any
  computer"): `leaks()` there refuses this PC's names (asked from the PC: user name, home, project, C:/pio3,
  Zig) in every packed file, and any full path in our own code; the simulator names no folder of one PC
  (`JC_VERSIONS`, set by local_dirs.py, else next to the program). The update feed's account name is the one
  allowed text. Test: `sim/test_usb_rescue.py` (display group); the USB read itself needs a clock on the
  cable - untested.
- **Frozen Excel files** (2026-12-03, the user: next to the clock exporting and importing its own file, "a
  frozen excel we know"): `sim/frozen/excel-<v>.xlsx` + `.json` - an export made by that release's simulator
  from made-up data (a place of its own: without one the clock looks up THIS PC's place - the first file had
  it), and what that clock held. Drill `frozen_excel` imports each through today's page (Import both) and
  compares every setting of its sheet, event and picture (pixels - `bmp_pixels_hash()`; ids are new on import,
  own icons drawn again); one today's version may not read: refused with the reason. A setting that rightly
  differs: `FROZEN_MAY_DIFFER` in resilience.py, with why. **Every release:** `python sim/make_frozen_excel.py
  <v>` at that release, from its own build (once - never remade), `utils/clean/check.py` on it, judged hits
  `--allow-line` ("FILE > PART" for a line inside the .xlsx). **Which stay** (the user, 2026-12-17): the family's
  version's file always (their real exports are made by it - a rule of its own); the last two releases' files always;
  no frozen Excel file younger than a week is ever removed. Any other may be offered for removal (never deleted unasked).
- **Before handing over a version:** `utils/ap_tests.py` (over the clock's own
  Wi-Fi: page, settings import, update install, then factory reset + restore
  from the exported Excel file on the setup page, compared with the start).
- **Firmware 2.x builds with a separate PlatformIO** (2026-10-18). 2.0 moved
  to Arduino-ESP32 3.x (ESP-IDF 5.5, 64-bit time - see the gotcha below),
  which only the community **pioarduino** platform supports. Its platform
  installs its own fork of PlatformIO's core into whatever PlatformIO runs it -
  run by the official PlatformIO, that half-failed and broke it (removed
  packages; repaired). So it lives on its own, touching nothing else:
  Python venv `%USERPROFILE%\.pioarduino\venv` (pip package `pioarduino`),
  packages/toolchains in **`C:\pio3`** (short on purpose: the framework has
  ~200-character paths and long paths are off on this PC). Build:
  `$env:PLATFORMIO_CORE_DIR="C:\pio3"; & "$env:USERPROFILE\.pioarduino\venv\Scripts\pio.exe" run -c pioarduino.ini`
  (add `-t upload` to flash). The official PlatformIO -
  `"$env:USERPROFILE\.platformio\penv\Scripts\pio.exe"` - still builds 1.x
  (tag `pre-64bit`) unchanged. PlatformIO isn't on PATH here either way.
  **The project file is `pioarduino.ini`, not `platformio.ini`** (2026-10-25):
  VS Code's PlatformIO extension (the OFFICIAL PlatformIO) treats a folder
  with a `platformio.ini` as its project, and on edits of it installed the
  3.x framework into its own packages (2026-10-22, and 2026-10-25 despite
  its settings; both times deleted again - 1.x refetches its 2.x). Without
  that file it leaves this folder alone. Every pio command here takes
  `-c pioarduino.ini`. Tag `pre-64bit` (1.x) keeps its own `platformio.ini`.
- **Versions come from git** (2026-10-26, `scripts/gen_version.py` writes
  `src/Version.cpp`, not in git): a release = a tag `v<a.b.c>`
  (`git tag v2.0.1`); a build of exactly that tag with the firmware sources
  committed is called just "2.0.1" - what the family sees. Anything else is
  e.g. "2.0.1-3-g1a2b3c4" (3 commits later, at that commit), "-dirty" with
  uncommitted firmware changes or new files not yet added (Data/config.json/events.json don't count;
  the rule: `scripts/version_rule.py`, shared by the firmware and simulator builds - 2026-12-13).
  Tags: v1.2.0 (= `pre-64bit`), v2.0.0 (start of 2.0, 2026-10-18).
  v2.1.0 = the version handed over with the clock (2026-11-06; earlier
  v2.1.0/v2.1.1 tags were removed and their work folded into it - the user
  wanted the first release a round .0; the old tag objects are listed in
  `C:\pio3\jc_clean\dist\old_tags_2.1.x.txt`).
  Major = new foundation / one-way step (2.0: framework 3.x), minor =
  features, patch = fixes. The old `version_base.txt` + `build_number.txt`
  (up to 2.0.0.0101) are gone; their compiler define made every build a full
  rebuild of everything (5-9 min).
- `Data/config.json`: commit it only when its *structure* changes (new or
  removed keys), together with the code that caused it. Value-only changes
  from syncing with the clock stay uncommitted - settings legitimately vary
  over time.

### COM5 / serial (2026-10-15/16)
- Upload failing with "Could not open COM5, the port doesn't exist" usually
  means another process holds the port, not that it's missing - typically a
  `pio device monitor` (e.g. VS Code's Serial Monitor) left open. Find it
  with `Get-CimInstance Win32_Process` (look for `device monitor`).
- Opening the port (any serial tool) can pulse RTS/EN and restart the board.
- `pio device monitor` refuses to run without an interactive terminal; from a
  script use pyserial (`C:\pio3\jc_clean\venv\Scripts\python`), with a fixed read duration so
  it closes the port itself.

### Full simulator (`sim/`, jcclock.exe, 2026-11-05)
The clock left for the parents on 2026-11-06 - from then on every fix and
feature is tested on the full simulator: the clock's whole program (all of
`src/`, unchanged) on PC stand-ins for the hardware only, real NTP, real
downloads, web on its own ports per kind of clock (`sim/sim_ports.py`), updates
across versions with trial and rollback. **Before every release, all of it in
one go: `python sim/run_all_tests.py --from <the family's version>`** - after the
builds, four groups (names: the user, 2026-11-11):
- **display** - what the screen shows, on jcsim's simulated time (prayer, brightness,
  show-windows, show-combos, retry, dates);
- **web-ui** (`sim/web_ui.py`) - every control of the pages, followed to the screen,
  and section `from_family`: a clock at their version with their data, updated over
  its own Wi-Fi to this build (everything kept), their old backup restored on a
  factory-new clock - this replaced the four trips in the run (2026-11-11);
- **resilience** (`sim/resilience.py`) - when things go wrong: Wi-Fi gone, power cuts,
  services down, bad updates, full flash, a complaint from a backup;
- **simulator-validity** (`sim/compare_web.py`): the simulator's web answers
  against the real clock's recorded ones. Only the stand-ins' part (library headers,
  status codes) still means much as the firmware drifts from the 2026-11-05
  recording - re-record at the parents' (`sim/record_clock_web.py`, or with only a
  browser: Settings > Clock software > Web answers > Record, emailed, then
  `sim/import_answers.py FILE` - bodies unpacked, headers as a set; 2026-11-14) and
  compare with that same version's simulator build. The list of requests is defined
  once, in Data/index.html (`RECORD_REQUESTS`); record_clock_web.py reads it there.
**Real-clock tools stay** for the laptop at the parents' (USB or the clock's Wi-Fi):
`utils/ap_tests.py` (the four trips), `sim/moments.py`, `sim/record_clock_web.py`,
`sim/measure_boot.py`. See `sim/README.md`.
**Quick timers in the test loops** (the user, 2026-12-03): `sim/quick_build.py [--variant words|numbers]` - a
whole copy of the project (C:/pio3/jc_clean/quick/tree) with 14 shared timers shortened (the list, with why each value,
is in it; never the outside services' politeness), its own firmware, simulators and version name `<v>-quick`
(old versions' programs look the new one up by the name in its firmware - sharing a name with the normal build,
the last built ran for both). A pass on it: env JC_VERSION / JC_SIM_BUILD / JC_FIRMWARE_BUILD / JC_CODE_TREE (it
prints them; a test's own build then builds that copy - build_clock.py hands over). The screen simulator keeps the
real timers. The night loop (C:/pio3/jc_clean/night_loop.py) runs 4 passes on it (2026-12-11, the user: normal plain; words+numbers as
one build, `quick_build.py --variant both`, starting at the uptime it carried least; the other two uptimes), and a few real-timer tests (its
REAL) beside them from the normal build on ports +30000. A release's full run stays on the real timers.
**Fast, and any part alone** (the user, 2026-11-11: no step repeated where a shared
start can branch; nothing locked inside a big script). The four groups run side by
side, each with its own clocks and ports (jcsim at below-normal priority so the
real-time clocks keep their timing): ~1 h 45 min one by one -> see the summary's last
line. Resilience runs `--jobs` at a time (each its own process and ports, longest first
by the last run's durations.json: 57 -> 10 min at 6). `--only GROUP|STEP[:PART]` picks
anything: `display`, `resilience:light`, `web-ui:chains.24_hour`,
`web-ui:from_family.update`, `prayer:"abroad request"`, `show-combos:shabbat3`. Web-ui
parts: class `Parts` in web_ui.py - a part names what it `needs` (run alone, that
runs first); parts sharing a moment are a stage: one setup (the clock at a Friday),
then ONE watch of the screen for all of them (`expect` / `expect_absent` - "absent" =
two whole rounds, `/state` "rounds"). A new chain: a part in a stage, not its own wait. Since 2026-11-08 it builds the firmware and
its own update package (in its run folder, never dist - `--package` tests a
given one) and stages today's `Data/` itself: it used to take the newest
package in dist and the last USB upload's page files (both stale). Every
simulated clock has its own ports, in **`sim/sim_ports.py`** only - no test
runs on the work simulator's (a drill stopped it once; the trips factory-reset
their clock). Resilience tests that need a particular day move their own clock there
(`to_friday_morning()`): two failed just for running on a Sunday. **Flash a release from its tag, never from a
later commit** (the version would read "2.1.0-6-g..."): `git worktree add
C:/pio3/jc_clean/wt210 v2.1.0`, build and upload there with
`PLATFORMIO_BUILD_DIR=C:/pio3/jc_clean/pio/build210` (2026-11-06). **A stand-in must behave like the hardware/library
it replaces, never like a shortcut** (the user, 2026-11-05: no PC time, no
"replacing" project code). Real clock's answers and screenshots:
`reference/` (out of git, OneDrive-backed - an exception to "generated files
outside the project": they can't be made again without the clock).

**Two simulators side by side** (2026-11-07, `sim/start_clock.py family|dev`):
`family` = the parents' exact build (`sim/family_version.txt`, kept in
`C:/pio3/jc_clean/sim/versions/<v>/`, never rebuilt - `build_clock.py` won't overwrite
a release's build) with their synced data, on 127.0.0.1:8070 - reproduce their
complaints there, after loading their latest Excel export into it
(`sim/seed_from_export.py <file.xlsx>`: imported through their version's page,
read back, checked row by row; 2026-11-09); `dev` = the working build and `Data/`, on port 80: http://localhost, and from any
device on the home network this PC's address (2026-12-12, the user; `--work-clock` - port 80 is refused to
every other clock, so no test can reach it; Windows asks once to allow it on private networks) (each start =
a USB flash: its own copy of the build and the page files, its data kept).
Independent: an event made on one is not on the other. Each clock's window
title says which one it is and its version ("Released v2.1.1", "Work v...",
"Test (web-ui) v...": `JC_TITLE` from the starting script, set by the clock
itself on every start; builds before 2026-11-07 get it from start_clock.py).
The work clock is also named "JewishClockWork" (browser tab, page, start screen;
start_clock.py, 2026-11-12); the family clock keeps the family's name.
`--hotspot` makes a clock's own Wi-Fi a real one for phones (Windows Mobile Hotspot,
`sim/hotspot.py`, 2026-11-13; one clock at a time; see sim/README.md). Port 80 on this
laptop is held by IIS (W3SVC, never used) until `sim/hotspot_admin_setup.ps1 -StopIIS`.
start_clock.py opens each in a classic console window (`conhost.exe`), not a
Windows Terminal tab - tabs cut the title short; that one window outlives the
clock's restarts, and the supervisor's lines show there, not in run.log.

**A stand-in keeps every promise the real thing makes** (2026-11-30): the PSRAM stand-in failed a SHRINKING
realloc, which ESP-IDF never does and ArduinoJson relies on - the simulated clock crashed where the real one
can't. `sim/test_psram_stand_in.py` checks those promises; `sim/test_fs_stand_in.py` the flash stand-in's
(sim/sim_fs.cpp, 2026-12-02: an append's position read 0 until its first write, so a full flash still grew). Every simulator crash prints its stack (function,
file:line, thread - `sim_win.cpp` simCrashReport(); the .pdb next to the build).

**The HTTPClient stand-in keeps the clock's timeouts** (2026-12-19): `setConnectTimeout()` / `setTimeout()` are kept
(default 5000 each, as the library); curl gets `--connect-timeout` (exact), and the no-data time N is kept by a watcher,
not by curl (2026-12-21): `simRunWatched()` (sim_win.cpp) reads curl's `-v` lines from a pipe handed to curl alone and ends
curl N ms after the request was sent (curl's "Request/upload completely sent off" - a POST: after its body; a redirect starts
over) or after the last data (the verbose lines, the `-D` header file and the `-o` body file growing, `-N` flushing them) -
never early, at most `Sim::HTTP_WATCH_PRECISION_MS` (6 ms, sim_platform.h) late. **The watcher is protected from the PC's load by
mechanism, not by a bound** (2026-12-23: the first one - a 15 ms poll on the thread at the priority it inherited, BELOW_NORMAL from
run_all_tests.py - ended curl 1166 ms after the data in loop 4 pass 4 and twice on 2026-12-21; the old 100 ms "starved thread"
allowance rested on 10 runs and no script): a thread of its own blocks in ReadFile on curl's pipe and stamps the steady clock the
moment curl writes (marker, redirect, data); the calling thread waits for the exact deadline (last data + N) on a high-resolution
waitable timer (timeBeginPeriod(1) where Windows has none) together with curl's exit and the reader's news; both run at
THREAD_PRIORITY_TIME_CRITICAL (15 in any process class - beats everything normal and above-normal; restored on every way out,
`WatchPriority`); the files curl writes are looked at every `HTTP_WATCH_POLL_MS` (5) by handles kept open - no CreateFile per look;
a killed curl is given HIGH priority first (its threads must run to leave: 6.3 s of tail on a busy PC, 3 ms now). The clock for a
request that never said "sent" starts the connect timeout after curl's FIRST WORD, not after the process start (a curl the PC does
not run for 13 s was killed before it had tried). Measured with `sim/http_watch_load.py` (the test program's measuring mode - one
silent POST again and again - below normal as the loop starts it, beside `sim/cpu_burner.py` busy loops; `--old` measures git
HEAD's watcher beside it): the interval minus N, old / new, 200 runs each: idle max 17.9 / 1.7 ms; 4 normal burners 70.5 / 1.0; 3
normal + 8 below-normal 92.7 / 0.8; 4 normal + 16 below-normal (curl needing up to 8 s to start) 10 of 131 runs over 115 ms, max
2368 / 0.7 - the numbers per condition are in sim_platform.h. 8 / 16 normal or 24 above-normal burners starve the test program
itself (curl took 15-60 s to start, 3-17 runs): the new watcher's lateness there 0.2-0.6 ms; they cannot be a pass's load.
**What the test judges is that interval, measured by the stand-in itself, never a call's wall time** (2026-12-21, the user
- "a wall-time bound can never be right under a loaded PC"): `Sim::httpWatched` (reset with `httpWatchReset()`) splits the
curl runs of a call into startup (call -> curl's "sent" line: the PC starting curl.exe and connecting, 0.06-0.4 s here and
1-4 s on a PC at 60-87% of its cores), server pace (sent -> last data), **watched** (last data -> the watcher ending curl,
one steady QueryPerformanceCounter clock) and tail; the test requires N <= watched <= N + `HTTP_WATCH_PRECISION_MS`, the
watcher (not curl) ending it, and wall - startup - server - watched <= `HTTP_CALL_OUTSIDE_MS` (so a late end is caught
wherever it hides). Bounds of 400, then 1000 ms on the wall time had both failed under load with nothing wrong in the
timeout; the first poll clock (GetTickCount64, 15.6 ms ticks) could also end a wait up to a tick early - fixed. Why not curl's `--speed-limit/--speed-time` (the 2026-12-19 version):
it averages both directions over several seconds, measured against a silent server with 1 s: GET 1.1-2.1 s, POST of 3 bytes
4.1 s, 30 bytes 8.1 s, and an answer stopping half way ~5 s + N late - so the update emails' real 20 s POST would have
lasted ~26 s+. If curl's wording ever changed and the "sent" line never came, the watcher's clock starts the connect timeout after
curl's first word and `Sim::httpWatcherFallbacks` counts it (the test fails on any). No total limit, as the library has none; codes -1 (no
connection) / -11 (connected, no data in time - also whenever the watcher ended curl). Until 2026-12-19 fixed `-m 60` /
`-m 300` let a silent server hold the clock's one download task far longer than the real clock would (a stopped test server
whose socket stayed open: 84 s). A test's HTTP server is stopped with `sim_ports.stop_server()` (shutdown + server_close - a
late request is refused at once). Test: `sim/test_http_client_stand_in.py` (display group; GET and POST bodies of 3-6000 bytes
to a silent server, an answer that stops half way, a redirect to a silent server, each within the precision; proven to
trip with curl's speed limit back (20 WRONG), a watcher ending curl 500 ms late (7), and the same lateness hidden after
its measure (7 - both proven again 2026-12-23 on the new watcher by a temporary Sleep(500) before / after the measure's
moment; and the old watcher trips the 6 ms bound under `sim/http_watch_load.py`'s loads). The measuring mode of the test
program (10th argument) is no part of the test. A change of the watcher: rerun `http_watch_load.py --old` and set the bound
from its numbers, never wider by hand.

**A program the simulator starts (curl) goes through `simRun()`** (sim/sim_win.cpp, 2026-11-15),
never `system()`: that hands the child every file the clock has open, and while a download
ran the clock could neither rename nor remove its half-written picture - the "flaky"
pictures_fill failure, always at the calendar's second download. Proven with a small test
program before the fix; the flash stand-in's rename retries that had hidden it are gone.

**Every control of the web pages: `sim/web_ui.py`** (2026-11-07 as ui_tests.py, part of
run_all_tests; ~7 min at 3 lanes, its own clocks from 8060). Coverage is measured in the
page, not declared: every control ever on screen (each select option, both
states of a switch, rows and buttons made on the fly, delegated ones) must be
used by a test, else the run fails with "UNCOVERED". **A new control needs a
test there.** Results must be checked on the clock (settings, events, files,
`/state` "screen" = what it shows), not "the click worked". Found on its first
day: the setup page's network list stayed empty (asked once, the clock said
"scanning"), Detect hidden after Connect, dead headings looking clickable,
wrong-year dates passing.
**Follow the chain to the screen** (the user, 2026-11-10): "saved" is not the
end - whatever the family sees on the clock must be checked there too (section
`chains`: the event on its reminder day / day / Hebrew day, at debug time). Each
step passing alone hid two dead ends: an own emoji icon saved but blank on the
clock, and the 24-hour switch saved but used nowhere on it. A new setting or
event field: a chain to `/state` "screen", not just to `/api/config`. Brightness
goes to `/state` "backlight" (the PWM output, 0..1 - the ledc stand-in keeps its duty).
Also measure what a test only counts: the Hebcal resilience test counted log lines ("once,
not per try") for months while the clock retried every 5 s - seen only when its
fixed 11-min wait became "wait for 3 tries" (2026-11-11, Calendar.cpp retryWaitMs - since
then 10, 20, 40 s, then a minute, checked on simulated time by `sim/test_retry.py`).

**Screen checks ask the clock, they don't watch it** (the user, 2026-11-15: "why real time?"):
chains took 37 of a full run's 48 minutes watching slides go by. Now `Parts.settle()`,
`screen_shows()` and `never_rounds()` ask the running clock for its coming rounds -
`/state?rounds=N` -> `MessageAggregator::upcomingRounds()`, the screen's own round code
(`roundSlots()`, shared with the real rounds) with its live settings and events, so "saved but
not picked up live" still fails. Once a run, `preview_matches_screen()` checks in real time that
the announced round IS what the screen then shows. Full run since then: ~11 min (display in 3
streams, web-ui 4 lanes, online_update split in three); the floor is resilience's real 5-min
update trial. A new screen check: through these helpers, never a watch of real rounds.
Fixed pauses hidden in helpers count too (`data_button()`): the check after it waits.

**Tests act like a person, as early as one could** (stage 3, 2026-12-03): index.html starts with
`#topbar`/`#shell` inert and `<html data-ready="booting">`; `setPageState()` makes it `1` once settings,
events and status are in (`error` while the clock doesn't answer, asked again; `reloading` while a restart is
followed or the page reloads itself). web_ui.py `install_gate()`: every Playwright action waits for `1` (a page
without the mark: taken as is), then has ACTION_MS - one limit for all, the default timeout; a failure is
a page to make faster/clearer, not a limit to raise. 2026-12-04 (the user): the limit 2 s, the goal GOAL_MS 1 s -
a wait between them passes but is reported with the page's slowest requests (SLOW, slow.json, "over the goal"
in the waits report) until its cause is found and fixed; then back to 1 s. One named exception, from the data: a lane's browser in its
first COLD_S = 60 s (5-6 browsers and clocks starting at once) gets COLD_MS = 5 s, its waits reported as "cold"
(since 2026-12-18 each lane starts once the one before has its browser up - LANE_BROWSER_UP; a 4962 ms stalled click).
A click that opens a page: its load, then ready(). An item of a list (a picture, an event, a network) is picked
by what it is (a `data-` mark with its id), never by its place counted from a list the test fetched itself - the
clock's lists need not keep an order (2026-12-05: the picture library's, an unordered map). Every wait is recorded where the test made it and
reported per run ("waits": count, typical, longest, places nearest the limit - `waits.json`). No calling the
page's functions to act (`editEvent()`, `loadConfig()`...): the search box, a reload, the button. The
simulator triggers only what the clock itself could (`NTPManager::forceSync()` exists only under JC_FULL_SIM).
**Waiting in tests - wait for what the step depends on, by its own sign** (the user, 2026-12-06: most loop
failures were "did this too soon / that happened before the other"). Four kinds, one helper each:
the page has finished what the last action started - every gated action waits for the page's own requests to be
answered and acted on, and a live save waiting its turn (web_ui.py ACTIVITY_JS, `page_settled()`, `opened()` for a
dialog; the page itself unchanged; an overlap on purpose: `with during_request():`); the clock has finished -
its file written (`saved_config()`), its value settled (`steady()`), its restart counted (`starts()`), never a
pause; "today/now" is the clock's (`clock_today()`); an overlap made on purpose checks it happened. `check_rules.py`
stops a build on a pause of 0.5 s or more or the PC's date in web_ui.py / resilience.py unless the line says why
(`pause-ok:` / `pc-time-ok:`) - the safety net; write them right first. No tests of rare moments (a power cut right
after a click): only stuck, deadlocked, not starting or critical (the user, 2026-12-06).
**Waiting in tests** (2026-11-15): never a fixed pause before a check - `wait(cond)` until it
holds (a fixed 1 s before the event editor's date conversion failed under a full run's load);
"must not change" = `stays(cond, T)` (web_ui.py, resilience.py): watched the whole time, fails at
the first change. Short pauses between typing steps may stay. The less-used controls have chains
too (section `chains`, from "Item 9": Show year, every content row Off/back, Omer wordings, rain/dew
days + nusach, when Hebrew-date events start) - dates picked on jcsim first, so the expected text
is the clock's own.

**Test clocks never ask the real update feed** (2026-11-16): each clock asks 3 min after its
start, a full run starts dozens - eight runs used up GitHub's 60 an hour. `sim_ports.no_real_feed()`
on every test clock's flash; only web_ui's "real update feed" check asks GitHub.
**The feed they ask is a stand-in** (2026-12-19, `sim/feed_stand_in.py`, started with the time relay, port in
JC_FEED_STAND_IN): GitHub's own answer for a repository whose latest release is older than the clock (tag v0.0.1,
published, package uploaded) = "up to date", nothing offered. Until then the feed was a closed port: the clock's own
first ask was a request with no answer and started an internet check no drill had caused (drills waited up to 4 min
for it). With no stand-in running `no_real_feed()` falls back to that closed port - never the real GitHub. Every
internet check says who asked for it in the log (`logInternetCheckStartedAfter`, NetHealth.h `Asker`): a drill that
counts checks counts those of its own cause (resilience.py `internet_checks()`), and fails on one of another cause.
**Test clocks ask a Hebcal stand-in** (2026-12-10, `sim/hebcal_stand_in.py`, started with the time relay):
each question asked of Hebcal once, the answer kept 30 days (C:/pio3/jc_clean/hebcal_cache, every real ask in its
asks.log), refusals handed over as they came. Drills that block Hebcal still do (world "blocked" comes first).
**The clock says when its calendar is late** (2026-12-10, Problems "calendar", Calendar.cpp checkCalendarAge):
downloads failing for CALENDAR_LATE_WARN_DAYS (7 - the user: Hebcal's people may keep Shabbat + a holiday;
a guard should sound only in a really bad case) -> Settings + "Error - see Settings", with the cause: no
Wi-Fi, no internet (NetHealth), or Hebcal itself. Drill: resilience `calendar_late`.
**Run logs are archived, not lost** (2026-12-10, run_all_tests.py prune_old_runs): a run folder removed
leaves its log-like files in C:/pio3/jc_clean/archive/<kind>/<day>.zip, kept 90 days - investigate every
failure's runs, not only the last. **A run folder is removed through `web_files.remove_tree`** (2026-12-20): folders
copied out of OneDrive are read-only, and `rmtree(ignore_errors=True)` left ~300,000 empty folders (3,400 run folders)
that every pass listed and walked again (~5 min of each). Folders holding no file at all are only noted in
`C:/pio3/jc_clean/sim/prune_leftovers.json` and passed over - removing what exists is the user's call
(`prune_old_runs(remove_leftovers=True)`).
**A pass's own overhead is cut by reuse, never by testing less** (2026-12-20, the user: 20 h for 10 loops): the version
file (`src/Version.cpp`) is no part of the screen simulator's, the pass firmware's or the quick firmware's fingerprint
(a copy of the project over a tree put another file there and rebuilt them), the five test programs are built only
when their command or sources changed (`build.link()` `.linked`, `--build-only`), the words+numbers pass builds
only the programs it takes (`--no-clock` / `--no-sim` of scrambled_build.py / nudged_build.py), and the screen tests'
four streams each take the next step of one list, longest first by the steps' last seconds of the same kind of build
(`run_all_tests.py display_seconds()`; fixed lists left one stream 150-300 s after the others).
**The PC's freezes** (2026-12-10/11, 2026-12-14): Windows' shadow-copy snapshots - its own at 02:00, the backup's,
System Restore's and Windows Update's, at many hours (22:09, 23:11, 00:15, 02:10, 03:05, 03:15, 03:52, 04:32 seen) -
hold every disk write 10-40 s, now and then the whole program. Found by the freeze itself, never by the hour (until
2026-12-14 two windows of the hour, read from the SIMULATED clock's time: a clock without the time was "02:00 in 1970",
its watchdog off for 6 min; a 23:11 restore point restarted drill clocks): sim_clock_main.cpp's probe writes a byte as the
flash stand-in does every 250 ms - one taking 1 s+ = writes held, logged "[sim] the PC held disk writes for N ms (until
HH:MM:SS, PC time)" - and the watchdog's own sleep running 3 s late = the program stopped; only that time is left out of
the watchdog's count. A night-loop pass that failed with such a freeze (5 s+) in a failed group's clock is run again,
"not counted"; every failed pass also lists what Windows recorded meanwhile (snapshots, Wi-Fi drops - night_loop.py
pc_events()). The PC's Wi-Fi drops every Sunday at 04:00 (the router): test clocks need none of the PC's internet.
**Test clocks' names: a stand-in** (2026-12-14, `sim/name_stand_in.py`, with the time relay): a time server's name
looked up once with the PC's resolver and kept 30 days (C:/pio3/jc_clean/name_cache); a failed lookup never kept; *.invalid
never resolves (RFC 6761). Before, the 04:00 Wi-Fi drop cost every test clock its time servers.
**A restart in a test** (2026-12-14, the user): `sim/restart_watch.py` follow_restart() - the clock's NEW start
answering (its run.log start lines; never "stopped answering" alone - a frozen clock does that too), sampled every
0.1 s; over RESTART_EXPECTED_S marked "SLOW RESTART" (reported, the test goes on), not back within RESTART_WATCH_S
failed. A wait the next steps depend on: `must()` (said as a failed check when not reached - never a silent
timeout the next click then fails on).
`set_world(...)` in resilience.py changes the world AS IT IS NOW - turning something back means saying so.
**Every web_ui section starts on the clock as it was** (2026-11-16): the runner waits for today's
downloaded calendar (`calendar_settled()`: Daf Yomi in `/api/calendar`), measures settings and
events before and after each section and puts back what it left (`put_back()`; "NOT PUT BACK" in
the lane's out.txt otherwise). Before, calendar_content left every row at "every round" and wifi
the home network's place in the home city - the next section in the lane ran on that.
**The page: answers can come back in any order** (2026-11-16, found under a full run's load):
a request per keystroke applies only the latest one's answer (handleAutoConvert); live saves go
one at a time (flushLiveSave) - two at once reached the clock in either order, an older slider
value was saved last. New on-typing requests: the same.

**Time-dependent checks run on simulated time** (the user, 2026-11-08): what the screen
shows at a moment (candles, day change, fasts, ...) is checked on jcsim - two minutes of
slides in ~3 s (`sim/test_show_windows.py`: 51 moments in ~45 s) - not by waiting on the
full simulator, which runs in real time (real NTP, real web). web_ui checks the page's
controls and what the clock saved; the screen at other times belongs in a jcsim test.

### PC simulator (`sim/`, 2026-10-17)
The clock's calendar/slide/drawing code compiled for the PC unchanged
(Zig as compiler), hardware replaced by stand-ins - see `sim/README.md`.
Use it to check what the screen shows at any date without touching the
clock; `sim/moments.py` checks it against the real clock pixel for pixel.
When `src/main.cpp`'s setup/loop changes, update `sim/sim_main.cpp` to
match; a new `src/` file the display path needs goes into `sim/build.py`.

**Checking the code (2026-11-14, nothing to install):** `utils/code_check.py`
(clang-tidy + the Clang Static Analyzer, from VS Code's C/C++ extension),
`utils/find_copies.py` (copy-paste finder), ruff/pylint in `C:\pio3\jc_clean\venv`,
and `run_all_tests.py --uptime-start half|wrap|1000y` (every simulated clock
starts as if up 24.8 days, 49.7 days or 1000 years - what a fresh clock never
shows; all three before a release). None of them caught a `strlcpy` with a wrong
size - copies go through `StringTools::utf8Copy` so that mistake can't be written.
`scripts/check_rules.py` stops every build (firmware and simulators) on a rule
the compiler can't check - today: no `millis()`/`micros()` outside Uptime.h.

**Every fix: the same mistake everywhere, through one helper** (the user,
2026-11-14). A bug fixed at one spot is not done: find every place with the same
pattern, fix them all through one shared function, list the places in the commit.

**Every change: aligned everywhere in the same step** (the user, 2026-12-14). A change of behavior, value, file or
text is not done until every part that depends on it agrees: the clock's modules, the page, the stand-ins, every
test and drill that assumed the old behavior, the runners and the night loop, the build variants (quick, nudged,
scrambled, check_rules), the logs and what reads them, the docs. Write down old assumption -> new, sweep for both,
list the sweep in the commit. (A loop found update_emails still assuming "a restart ends the wait" the day the
waits were made to survive restarts.)

**Decide by the real marker, never a stand-in for it** (the user, 2026-12-13, after the Wi-Fi join was judged by
an event's age: "one of our major bugs, in the clock and in the tests and drills"). A whole-project audit found ~60
cases of nine kinds; each has its rule - in the clock, the pages, tests, drills and tools alike:
1. A result says what it answers: an ask number, a sequence, the identity it was made for (network, place,
   owner, version) stored WITH it and compared before use (Calendar's place stamp, the Wi-Fi report's seq + name,
   place search `ask`, `uploadEndedEarly(owner, &busy)`). A request flag is cleared only by an answer to that ask
   or a later one.
2. A check after an action must not be true already before it (tests: prove the "before" state first, else the
   check proves nothing - resilience light / low_memory do).
3. "Nothing heard" is not "fine": a failed scan, an empty answer, a missing file - "could not check", said so
   (nameProblem `g_heardOk`); a probe with a defined answer takes only that answer (generate_204 -> 204).
4. Never decide by wording: a code, flag or enum next to the text (checkReply `stray`, the update's `busy`);
   texts are for people. The page acts on status codes (apiSend()), never on 'OK' or a message's words.
5. Time, file dates, positions or uptime do not stand in for the thing (a reply's age is not whose reply it is;
   a PC-time window is not "this failure was the freeze").
6. One decision, one place - two copies drift (a stand-in's own copy of a clock rule, a test's copy of a limit).
7. A fix spreads to every module with the same need, through one helper (Restart.h `writeBeforeRestart()` for
   every write waiting for a still screen).
8. A stand-in keeps the real thing's timing and failures (a Hebcal stand-in answering instantly hides races).
9. "Worked once" is not "still working": a failure for a passing reason is tried again (pictures), a faulty
   sensor's state is left when it works again (AmbientLight::fault()); cause stored with the failure, not read
   from the state later (Calendar `s_fetchCause`).

## Gotchas

### Headers belong in `include/`, not `src/`
A header placed in `src/` next to its `.cpp` silently shadows the real one
in `include/` (quoted `#include` resolves same-directory first). Happened
to `BrightnessManager.h` — fixed 2026-10-07; the shadowed copy in
`include/` had also drifted out of sync (wrong `begin()` return type).

### LittleFS paths are case-sensitive
`/img/` ≠ `/IMG/`; mismatches fail silently (missing file, no error).
Currently clean — no case-mismatched duplicates in the repo (checked
2026-10-07) — but re-check if a load ever silently comes up empty.

### Wi-Fi: don't redo first-boot work on every reconnect
This device reconnects often under marginal signal (brief blips, not just
outages). The code used to treat every reconnect like a first boot —
rebuilding the HTTP server, cycling mDNS inline, re-syncing geolocation,
rebuilding the AP — which under poor signal snowballed into a fully
unresponsive device. Fixed in `WebUI.cpp`/`WiFiManager.cpp`; read those
comments before changing reconnect behavior again. Also added: a 20s task
watchdog in `main.cpp` (the ESP-IDF default only covers CPU0's idle task,
not Arduino's `loop()`).

### Wi-Fi: which access point the clock is on (2026-10-17)
The home network has several access points with the same name (log of a
roam scan: `AP-1` ch9 ~-71 = the usual one, `AP-2` ch9 ~-96 = far node).
Up to three networks are known (2026-10-21: `wifiSSID`, `wifiSSID2`,
`wifiSSID3`). `connectSTA()` joins the last connected one first
(`wifiLastNetwork`, no scan); only if that fails a quick scan picks the
strongest other one (`servicePickScan()`, logged `joining "..." (heard ...)`).
Settings' "Connect" button moves it on purpose (`Connect pressed for ...`).
Connecting always joins the strongest (`connectSTA()`, full-channel scan);
while connected, `serviceRoaming()` moves to a clearly stronger one if the
signal stays weak - tested by walking away with a phone hotspot: switched
in 7 s. **Gotcha:** a phone hotspot with the same name+password counts as
part of the network - the clock (and the PC) happily join it and get a
different subnet (a different subnet). If the clock "stops answering" at its usual
IP, try `jewishclock.local` and check `/api/status` "ip" before theorizing.
The `WIFI reconnected` log line names the access point (`ap=`) and channel.

### Never run a blocking call (HTTP, or anything else) from the main loop task
`Calendar.cpp`/`GeolocationService.cpp` used to run synchronous HTTP fetches
inline in `Calendar::update()`, on the same task as Display rendering and
the web server. One fetch measured freezing the whole device for 2.75s —
long enough to kill an in-progress page load. Not a WiFi quality issue:
external-server round-trips are just inherently slower than anything local,
and blocked everything else regardless of signal. Fixed by moving only the
network I/O to a dedicated FreeRTOS task (`Calendar.cpp`'s "Async HTTP GET
helper"); parsing/caching stays on the main thread. This is the *only*
background task in the codebase — before adding another, measure that the
synchronous version actually blocks something, the same way this one was
found, using `main.cpp`'s `TIMED_STEP` instrumentation (kept in permanently
now — it was removed once before, only for this exact bug to resurface).
Since 2026-10-24 that task also parses the main calendar download and writes
the calendar cache file (from a snapshot copy), once per refresh - measured
on the display loop before: 43 ms parse, ~155 ms per save (twice).
NTP's server-name lookup (2026-10-16) is non-blocking too, but without a
task of our own: it's handed to lwIP's existing task (`tcpip_callback` →
`dns_gethostbyname_addrtype`) and the answer arrives by callback - see
`NTPManager.cpp`. Prefer that pattern where a library offers a callback.

### Persistent event history: `DiagnosticLog`, not another one-off file
For anything worth correlating after the fact (reconnects, retries, boot
events) across hours/days, not just the live serial view: `DiagnosticLog::record(category, fmt, ...)`
(`DiagnosticLog.h`/`.cpp`). Always prints live *and* appends to
`/log/diagnostic_log.txt` on LittleFS (own folder: in the root it made LittleFS compact the root's change list every ~9 lines, ~250 ms), capped at 128 KB per file with two-file rotation (32 KB until 2026-11-07; the page, Get log and the sync script read both files)
(`.old` on overflow) — survives reboots, not `uploadfs` (see above). Fetch
via `GET /api/debug/diagnostic-log`, viewable in the UI's Advanced section.
Added 2026-10-08 after an mDNS investigation where only live serial logs
were available and the issue had already passed by the time anyone looked.
Each flash write is a short screen pause (measured 2026-10-25: up to 287 ms
per line with open/close), so lines wait and go in one write when the
screen stands still (see "Writes the clock does by itself", below). They wait in RTC memory
(kept by a restart, crash or watchdog reset - not by a power cut, nor by a
USB reset pulse, which counts as power-on). Reading the log writes them
first. `/api/status` `logWrites` = writes and their times.
`LOG_AT(...)` persists too (it calls `record()`). Anything retried while it
fails (downloads, lookups) uses `DiagnosticLog::Streak` instead (2026-10-24):
one line when it starts failing, one when it works again - a line per retry
filled the log. The log starts right after the filesystem mounts (main.cpp),
so failures loading settings/events are in it.

**Every failure in the log, with what/why/how (the user, 2026-12-01: "no 'I wish the log had...'").**
Helpers, all in `src/LogTools.cpp` (clock and both simulators): `Streak` (one line when a retried thing
starts failing, one when its reason changes - at most hourly - and "works again after N in T"),
`recordOnce(key, ...)` (stays wrong, met again and again: a picture, a time zone), `recordLimited(key,
gap, ...)` (floods: "+N like it in T"), `duration()`. Every web refusal: `WebUI::refuse()` (logs
code, route, client, reason - limited per route; check_rules.py stops a build on a bare `send(4xx/5xx`,
a hand-built one is marked `REFUSAL_LOGGED`). Every restart says why (`Restart::now(why)`); every start's
BOOT line names the reset and the step running before it (BootNotes, RTC memory). Downloads: their reason
from `NetHealth::describeFailure()` / `describeAnswer()`. A line longer than LINE_MAX_BYTES is cut ("~")
- split it in two rather than lose the end. The page's JavaScript errors go to the log too (index.html,
first script). A new failure path: one of these, with the numbers that explain it.

**Log timestamps must never take a lock** (2026-10-16). `record()` used to
get its time from `NTPManager::getDateTime()`, which takes NTPLock - and
NTPManager logs while already holding NTPLock, so a logged DNS failure
deadlocked the main loop and the watchdog rebooted the clock every ~25 s.
Timestamps now come from `debugAdjustedNow()` (`include/DebugTime.h`):
lock-free, debug offset included, "unsynced" until NTP's first sync this
boot. Anything that logs must not call back into a module that may be
holding a lock while it logs.

**Don't `req->send(200, contentType, someString)` for arbitrary/dynamic
content.** That overload round-trips through `const char*`
(`WebRequest.cpp`'s `send()` calls `content.c_str()`), and
`AsyncBasicResponse` then assigns that into its own `String` via
`operator=(const char*)` — which stops at the first NUL byte, silently
truncating the response to whatever came before it, with Content-Length
*matching* the truncation (so no size mismatch to notice). Hit live
2026-10-11: one stray NUL landed in the diagnostic log's very first-ever
line, and `GET /api/debug/diagnostic-log` returned the same truncated ~16
bytes forever after — looking exactly like the log had stopped growing,
even though `record()`/`readAll()` were both working fine the whole time
and the file was genuinely tens of KB and growing. Cost hours chasing
filesystem corruption and task-concurrency theories before checking the
response path itself.

First fix attempt — `req->beginResponseStream(contentType)` +
`response->write(data, len)` — solved the NUL-truncation (explicit length,
no `const char*` round-trip) but turned out to still build the entire
content in RAM before handing it to the response buffer, i.e. two full
copies alive at once. The first time the log was actually large (tens of
KB), that double-buffering exhausted the heap and crashed the live device.
**Real fix**: stream straight from LittleFS instead — `req->send(LittleFS,
path, contentType)` (`DiagnosticLog::sendTo()`) if the content already is a
file, or write it to a temp file first and then do the same
(`req->beginResponse(LittleFS, tmpPath, contentType)`, see `/api/backup`)
if it's computed in memory. `AsyncFileResponse` reads the file in small
chunks on demand — genuinely one copy in RAM at a time, confirmed via the
library source, not just by analogy. Reserve `beginResponseStream` for
content you're certain stays small (it never got fixed at a general level,
just avoided here) — anything that *could* grow large needs the file-based
pattern, not this one.

### Every JSON/text response sends `Connection: close`
`WebUI::sendJson()`'s `req->send(200, contentType, String)` builds an
`AsyncBasicResponse`, which unconditionally adds `Connection: close`
(library default) — the client can't reuse the TCP connection for its next
request, no matter what it asks for. Harmless for one-off requests; real
cost appears if something ever fires several requests back-to-back, since
each pays a fresh connect, and the browser's per-origin connection limit
(6 in Chrome) queues the rest behind that. Confirmed live 2026-10-11: the
Web UI's `fetchHebrewOnlyAges()` fired one `/api/calendar/convert` POST per
Hebrew-only event (~26 on this family's event list) — a HAR capture showed
~2.5s of page-load stall, almost entirely this. Fixed there by computing
the values server-side in `/api/events/list` instead of removing the N+1
round trips one-by-one (see that handler). Not fixed at the response-header
level — only matters again if some future feature reintroduces a request
burst; if so, this is the first thing to check.

### ESPAsyncWebServer: a registered route also matches every path under it
`g_server->on("/api/events", ...)` matches not just that exact URL but also
`/api/events/anything` — `AsyncCallbackWebHandler::canHandle()` (library
source, `WebHandlers.cpp`) treats a plain URI as a prefix via
`url.startsWith(uri + "/")`, and the server dispatches to the *first*
registered handler whose `canHandle()` returns true (method must also
match — a GET handler never swallows a POST request to the same path).
Registering `/api/events/delete` and `/api/events/import` *after*
`/api/events` (POST) meant every request to those two was silently
swallowed by the shorter route's handler instead — both returned its
"Missing body" error, never their own code. Found live via `curl -v`,
confirmed by hitting an unrelated nonsense sub-path (`/api/events/blahblah`)
and getting the same wrong response instead of a 404.

Fixed properly 2026-10-10 by never leaving a handler on the bare `/api/events`
path at all — every endpoint under it now has its own named sub-path
(`/api/events/list`, `/api/events/upsert`, `/api/events/delete`,
`/api/events/import`, `/api/events/excel-template`). With no handler sitting
on the parent path itself, nothing registered under it can ever collide,
for *any* method, regardless of registration order. Prefer this over
registration-order juggling for any future endpoint family under `/api/`:
give the "plain" operation (list/get) its own sub-path too, don't leave it
on the bare parent.

### The place follows the Wi-Fi network; time zones come from Data/tz.csv (2026-10-24)
Each known network has its own place (`Location.h`); joining a network makes
its place active - no monthly re-lookup (it only re-guessed from the IP). The
clock's time runs on a POSIX rule; the services give only zone names, so
`Data/tz.csv` maps name -> rule. Regenerate with `node utils/make_tz_table.js`
when the world's time-zone rules change (it checks every rule hour by hour for
10 years and leaves out zones without a fixed rule; Israel uses its built-in
rule). Local time is `localtime_r()` - never `t - mktime(gmtime(t))`, which is
an hour off for hours around each summer-time switch (was in
`getLocalEpoch()` until 2026-10-24; caught by testing four cities at their
switch moments with the debug time).
**City customs follow where the clock is** (the user, 2026-12-12: "all things"): Jerusalem 40 min + Shushan Purim,
Haifa / Zikhron Yaakov 30 - inside the municipal boundary (include/LocalCustomsAreas.h, made by
utils/make_custom_areas.py from OSM), for a place set, approved or only looked up alike. One rule,
`LocalCustoms::cityOf()` - the clock and jcsim's stand-in both ask it (the stand-in's own copy once drifted).
Test: `sim/test_local_customs.py` (against Hebcal's own times for the same spot).

### The clock runs for years: uptime is 64-bit (2026-11-14)
Nothing may go wrong because the clock has been up N days, for any N up to 1000
years. `millis()` is 32-bit (wraps every 49.7 days; signed comparisons go wrong
from 24.8) - it stopped NTP for weeks (a "0 = now" read as a moment 24.8+ days
ago). All of the firmware's timing is `Uptime::ms()`/`us()` (64-bit esp_timer,
292,000 years) and `Timer` (include/Uptime.h: "not running" is its own state,
never a special time value); `scripts/check_rules.py` stops a build with
`millis()`/`micros()` anywhere else. Counters that grow by themselves: 64-bit
unless they provably last 1000 years at their real rate. NTP's 32-bit seconds
are read past 2162 by the latest time seen (`/time_seen.txt`, NTPManager.cpp
timestampUnixMs(): the era nearest it, RFC 5905's +-68 years - since 2026-11-17; the
"first at or after seen - 1 year" rule turned a real 2026 answer into 2162 after a wrong
saved 2036). Libraries (Wi-Fi, web server, lwIP) still use 32-bit millis() -
the simulator replaces them, so `--uptime-start` doesn't test them.

### System messages are English; the status slide (2026-11-14)
Messages about the clock itself (all in `include/Texts.h`) - "Connecting to ...", "Waiting for the time...",
"Internet unreachable", "Clock's Wi-Fi: <name> - password <pw>", "No NTP for 3 days" - are
English in every display language (the user); events, holidays, dates follow the
language. The status slide (MessageAggregator.cpp offlineNotice()): the clock's own Wi-Fi
(its name now: the clock's or "...-Setup") every round for 3 minutes after a start and
whenever offline - no lockout, the clock has no buttons; online but no time server for 3
days: the longest NTP wording that fits the window (fit by measuring). Test:
`sim/test_status_slide.py` (jcsim `--ntp-silent-hours`).

### Dates: DateRules.h is the one place (2026-11-14)
Every date that comes in - typed, imported, restored, the clock's own files,
Hebcal's answers, the calendar cache, `/api/calendar/convert`, debug time - is
checked by `include/DateRules.h` (30 Feb never; 29 Feb / 30 Cheshvan / 30 Kislev /
30 Adar I / Adar II only without a year or in a year that has it), and event
dates in other years are mapped there (29 Feb -> 1 Mar) or by JewishDateEngine's
Hebcal rules. A new way in for a date calls DateRules; never a bare sscanf. The
page asks the clock before an Excel import (`/api/events/check`) and names each
problem's row and the file's own column headings. The mapping functions check their
own input (resolveGregorian / resolveBirthdayOrAnniversary / resolveYahrzeit: a date that
isn't one maps to nothing) and give only real dates.

### Time sync follows the SNTP rules (2026-11-17, NTPManager.cpp)
Until then a reply was taken if its time field wasn't zero, and the gradual correction ran the
wrong way (a clock 1 s behind ended 2 s behind - proven with the code copied into a test). Now
(RFC 4330/5905/8633): a random stamp per question that the reply must carry back (no late,
repeated or forged reply), sender = the address asked, mode 4, LI != 3, stratum 1-15,
kiss-o'-death obeyed, root distance < 1 s; half the round trip added. Off < 50 ms: left;
< 1 s: slewed at 5 ms/s (never backwards); more: a jump only when a second reply (the next
server's) agrees within 0.5 s - also a first sync > 400 days from `/time_seen.txt` (which then
follows a confirmed earlier time). A first opinion on a jump counts 4 x SAME_SERVER_MIN_MS
(CONFIRM_MAX_AGE_MS); two that disagree = a failed ask, again in 64 s doubling - not the regular
interval (2026-11-21, found by a numbers run under load). The regular question: every 5.5-6 h,
drawn anew after each sync (SYNC_JITTER_MS - the NTP Pool: "at random times").
**A packet's time is taken where it happens** (2026-11-30, NTPManager.cpp `StampedUdp`): lwIP's raw UDP -
a reply stamped by lwIP's task on arrival (udp_recv callback), a question just before it leaves. With
WiFiUDP the main loop's reading time counted as travel time: a busy pass (flash write ~300 ms) set the
clock half that late and let a forged "held" time through (resilience ntp, once the simulator took the
chip's durations). A reply arriving after REPLY_TIMEOUT_MS is late by its own arrival. Stand-in:
sim/sim_net.cpp (a thread per pcb hands packets over as they arrive). A new measured network time: the same.
**Politeness, from the sources, not guesses** (2026-11-21, the user: "read the reply and act upon it,
always, everywhere"): never the same server within SAME_SERVER_MIN_MS = 60 s (RFC 4330 s5; s10's 15 s
is the bare floor; Cloudflare/Google state none) - a forced sync waits too. A kiss-o'-death RATE = the
longer of 5 min (doubling while repeated) and the kiss's own poll field, at most 2 h (RFC 5905 s7.4,
RFC 8633, the reference implementation); DENY/RSTR = KOD_DENY_WAIT_MS (7 days, then one question; until it
leaves the list - 2026-12-14); others = an unusable reply. A server's name looked up again
at most hourly after trouble, else daily (NTP Pool), each server's address kept by its slot.
**Every server's wait survives a restart** (2026-12-14, the user: "yes"; `include/ServerWaits.h`, `/server_waits.json`):
a host's Retry-After / X-Ttl (Calendar), the feed's, the mail service's, a RATE or DENY kiss - one place, keyed by
host or server name; before the first sync the time left counts from the start. A server taken off the list loses its
waits ("remove and re-add" clears a refusal). Drills: ntp_rests (RATE across a restart, re-add), ip_api_hold.
**The internet check asks by address first** (2026-12-14, the user: "I don't like the probably" - check where the
problem is): ping (lwIP raw ICMP, `NetProbe.cpp`) to Config.h INTERNET_PING_ADDRESSES; none answers -> the web check
(generate_204), and that one answering = "this network answers no ping" (logged; ping again after a day or on another
network). With the internet there, the names: NAME_CHECK_NAMES asked of lwIP's name service (an answer from its cache
decides nothing) -> `NetHealth::namesDown()`. Names down: no time server blamed, each asked at the address that last
gave good time (`ntp_trouble.json` "addresses"; usable unsynced, else 30 days), such an address silent = forgotten;
downloads' cause "the name service". **Backup DNS** (2026-12-18, the user: the family can't restart the home's
router; "we might be over-engineering" - this instead of more checks or a screen message): at every address the clock
gets, Config.h BACKUP_NAME_SERVERS go into lwIP's empty slots (`NetProbe::addBackupNameServers()`; the third slot DHCP
never writes, the second only if the network gave one) - lwIP moves on by itself after ~7 s of silence (esp-lwip
dns.c, read from the source). Simulator world: blocked "dns" = the network's own silent (names after 7 s, via the
backup), + "outside_dns" = no name answers (after 21 s; downloads by name fail) - sim_net.cpp asks the three slots as
lwIP does; "ping" (no echo); drills' servers by name: `127-0-0-5.ntp.test` (sim/name_stand_in.py). Drills: names_down,
ping_blocked, calendar_late (its "only the network's DNS down" step proves the backup).
**A silent server: the internet checked first, at once** (the user's design, 2026-11-21): nothing else
asked meanwhile; `include/NetHealth.h` checkNow() - the check above (ping, else the web check), or any
server's answer since the silence. Internet there -> that server's fault; none -> nobody's, watched
(a check at most every PROBE_MIN_GAP_MS), and when it answers the time is asked at once "as if nothing
happened". Same for a name without an address. **"Not recommended"** (troubleWith()): a server that
failed while the internet worked (silent, unusable reply, kiss, no address) rests (60 s doubling to
SILENT_REST_MAX_MS while failing), goes to the bottom - asked only while every recommended one rests
after a failure (one merely asked within the minute is waited for) - and the next is asked at once.
Once a day (20-28 h, random) it gets one question; TROUBLE_GOOD_DAYS good answers on separate days clear
it, a failure starts the count again. Kept by name in `/ntp_trouble.json` (isClockDataPath, written on a
still screen), `/api/status` "ntpTrouble", shown under its box in Settings > Advanced.
**A test compares the clock's time with the PC's at ONE instant** (2026-11-30): `/state` `utcMs` and
`pcUtcUs` are read side by side by the simulator (sim_win.cpp simPcUtcMs). Reading the PC's time around the
request put the clock up to 28 ms ahead: /state waits for the main loop's pass (the clock lock) before it
reads. The PC's time in Python: `sim/pc_time.py` - Python 3.10's time.time() moves in 15.6 ms ticks on Windows.
A number past ~9 digits leaves ArduinoJson as a whole number, never a double (it keeps ~9 digits).
**Test clocks never ask the real servers** (that night's "outages" were the test runs themselves: dozens
of clocks from the home address got rate-limited by a pool server - "RATE" kisses, silent drops):
`sim/time_relay.py` answers them with the PC's time (JC_NTP_RELAY, started by run_all_tests /
web_ui / resilience; sim_net.cpp hands the answer over as from the server asked). Real servers only
for drill boot_ntp (`Clock(real_ntp=True)`), the old-version drills and from_family, and the tests'
reference `clock_facts.ntp_now(SAME_SERVER_MIN_MS)` - spaced in real time across all test processes
(`C:/pio3/jc_clean/ntp_reference_rest.json`), kisses obeyed. (A days-long watch of the three servers,
utils/ntp_watch.py, found the cause within minutes - a "RATE" kiss while a test run was on - and was
removed the same day; its replies: reference/ntp_samples_2026-11-21.txt.)
**Any server's "wait"** (HTTP 429/503 Retry-After; GitHub's 429 / 403 rate limit and its reset) is
obeyed: Calendar's one download helper, OnlineUpdate's feedGet(). Drills: resilience `ntp`
(sim/resilience.py FakeTimeServers: 127.0.0.1-3 and `fresh()` ones - each part on servers never asked,
so the 60 s rule doesn't stretch the drill; port 123 redirected to the servers' port, which the clock gets AT ITS START
(2026-12-22: `Clock(ntp_port=srv.port)` -> JC_NTP_LOCAL_PORT, read by sim_net.cpp before any question; the servers are
started before the clock; a supervised restart keeps it; `/ntp-port` only changes it mid-run - its first use, after the
start, lost the first question now and then; drill `ntp_first_question`); /ntp-sync
= a question as soon as one may be asked; /state "utcMs") and `ntp_outages` (a silent server with the
internet up, the internet cut mid-question and back between two checks).

### Midnight: one moment per main-loop pass (2026-11-21)
The user: midnight "should either be ignored or taken into account - but not just left to chance".
`main.cpp` `loop()` calls `NTPManager::beginPass()` first and `endPass()` last: every time read in
between (getTime / getDateTime / getLocalEpoch, any module, the web task too) is that one moment - a
new day only comes between passes, never between the calendar's step and the slides'. Every place
that uses the date or time, and its verdict: `docs/midnight.md`. Test: `sim/test_midnight.py`
(display group). A new main-loop step that reads the time needs nothing more; one that runs in its
own task reads the live time - say there why that is safe.

### Time is 64-bit since 2.0 - keep it that way (2026-10-18)
Arduino-ESP32 2.x had 32-bit `time_t`: wrong dates from 19 Jan 2038 (seen
for real when a too-early test date wrapped the clock to 1948). 2.0 uses core
3.x (64-bit `time_t`); `NTPManager.cpp` has a `static_assert` that fails any
build with 32-bit time. Never store seconds-since-1970 in `long`/`uint32_t`
(32-bit on the ESP32 - and on Windows, where the simulator had its own 2038
bug); use `time_t`/`int64_t`. NTP's own 32-bit seconds wrap on 7 Feb 2036 -
`recvPacket()` picks the era (valid to 2162). Checked on the clock at 2038,
2040, 2100, 2240, 2300 (`sim/moments.py`, y2038... moments).

### Core 3.x: a Wi-Fi event handler must never take a lock (2026-10-18)
In core 3.x, `WiFi.mode()` waits until the Wi-Fi start event has been through
every registered handler. `WiFiManager` calls it while holding `WiFiLock`, and
its event handler took the same lock - the first connect deadlocked (both CPUs
idle, 20 s watchdog reboot). The handler now only writes atomics; keep it so.
Also new in 3.x: `File::name()` is only the file's own name - use `path()`.

### Writing flash pauses everything - including the screen (2026-10-18)
While the ESP32 erases/writes flash, both cores pause any code running from
flash for the duration (tens to hundreds of ms per erase). During an update
upload (2 MB, ~25 s) every display frame was cut into pieces - 250-750 ms
per frame in the log ("SLOW STEP: DisplayManager::update"), a visibly
flickering screen. Now a still "Updating..." frame is shown for the whole
upload (`DisplayManager::showStill`, driven from main.cpp via
`Updater::uploadInProgress()`). Same cause, smaller: loading an image from
flash the first time it was shown (1.1 s for the candles) - images are now
preloaded at startup. A "SLOW STEP" on the display step during a flash
write is the pause, not the drawing; check what was writing at that moment
before suspecting the display code. Also: the main loop touching LittleFS at
all (even `exists()`) waits while another task writes a file (~230 ms
"SLOW STEP: MessageAggregator::loop" during log writes from the web task,
gone with the change) - checks for
pictures use `DisplayManager::hasImage()` (memory) for that reason, and the
calendar cache is written only when its content changed (2026-10-25).
**Writes the clock does by itself wait for a still screen** (2026-10-30):
the log, the calendar cache, learned light and a network's place / last
network (`Storage::saveConfigSoon()`) are written when
`DisplayManager::goodMomentToWrite()` says so - the screen has stood still
for 0.3 s, or after 60 s of waiting; in single-scroll mode (never still)
after 2 s, so a burst goes as one write. Writes the user asked for
(settings, events, pictures) go at once. Failure lines wait like the rest
on purpose: waiting lines survive a crash or watchdog reset (RTC memory),
only a power cut loses them - an "urgent" path was built and reverted
2026-10-30 as unneeded. A restart the clock makes itself writes them first:
every one goes through `include/Restart.h` (2026-11-21 - a failed trial's own
line was lost: the older version it went back to didn't read RTC memory);
check_rules.py stops a build with a direct `ESP.restart()`. Any new automatic write should use the same check.
**Each waiting write also says whether it waits** (2026-12-16): `Restart::writeBeforeRestart(write, isWaiting, name)`;
`/api/status` `writesWaiting` = the modules holding one ("" = a hard reset now loses nothing). Tests wait for "" before
the reset button (web_ui `restart_clock()`; `writes_can_wait=False` where the flash is full on purpose) - a problem
put right after its "OK, seen" (its record's removal, waiting for a still screen) was lost by a reset seconds later and
listed again after the restart (loop 15, the name-twin problem). A new automatic write: registered there with its probe, and its write holds a
`WritesUnderWay::Writing` from before it clears its flag until the file is on flash (2026-12-17: "" came during the write).
`/api/status` `screenStill` shows it live; checked 2026-10-30: 18 of 18
log writes on a still screen.
**Measure hitches, don't guess** (2026-10-22): `/api/status` has
`displayHitches` / `displayBigHitches` (frame gaps > 100 / 250 ms since boot);
read them before and after repeating one kind of request. That's how the
picture list (opening 28 files, 0.9 s) was found to freeze the screen while
picture downloads didn't. Lists and downloads of pictures now come from the
display's memory (`DisplayManager::imagesIn()` / `imageFile()` - the same
bytes as the files); uploads still hitch (flash writes, unavoidable).

### The web server runs on core 0, alongside the main loop (2026-10-22)
`CONFIG_ASYNC_TCP_RUNNING_CORE=0` (pioarduino.ini): on core 1, at priority 10
over `loop()`'s 1, every slow request froze the screen for its whole length.
Now handlers run truly in parallel with the main loop. A handler may read
main-loop data, but must change it only under its lock (EventsLock,
DisplayLock, NTPLock, WiFiLock) or by setting a request the main loop
carries out (atomic flag - e.g. `Calendar::clearCacheAndRefresh()` /
`requestManualGeoSync()`, done in `Calendar::update()` step 1a). Never load
a file while holding DisplayLock: the screen waits for the whole read
(`DisplayManager::isImageUsable()` reads first, then locks to store).
**A file open in one task can't be renamed or removed by the other** (2026-12-04): esp_littlefs
answers EBUSY (littlefs itself would allow it) - a save's rename over a file /api/status was reading
failed. Every rename/remove goes through `FileTools::rename()`/`remove()` (wait up to 1 s, logged;
check_rules.py stops a build with a bare `LittleFS.rename/remove`). The simulator runs web requests
beside the main loop since then too, and its flash stand-in refuses the same way (sim_fs.cpp openPaths()).
**What a request keeps across its pieces (an upload) is that request's** (2026-12-04/05): pictures/icons one slot
per request (WebUI.cpp `Uploads`), updates one owner at a time (`Updater::uploadBegin(owner, ...)` - a second
one, from the page or the online install on its task, refused 409 "another update..."), saves of one file one
at a time (FileTools `WriteTurn`) - never a shared static a second request resets. Drills: resilience
`uploads_at_once`, `updates_at_once`.
**A lock the screen reads under is never held for a flash write** (2026-12-05): events change only through
WebUI.cpp `changeEvents()` - under the save turn (EventsLock.h `SaveTurn`: one change at a time, whole length)
a copy is changed, written, then swapped in under EventsLock. Order: the turn, then EventsLock - never the reverse
(logged as a bug, the simulator stops). A factory reset holds the turn and closes it until the restart. Drills:
resilience `event_saves`, `reset_during_saves`.
**The settings have one lock too** (2026-12-06, `include/SettingsLock.h`): a save measured config.json from the
live settings and then wrote it from them - a page change in between = "only 2643 of 2631 bytes", the save failed.
Every change of g_cfg holds a `SettingsLock::Guard` for the assignments only (no flash write, no other module's
lock inside - their calls go after it); a save and GET /api/config work from `SettingsLock::copy()`; one setting
saved on its own: `Storage::changeAndSave(cfg, change)`. Order: the settings' save turn, then the lock - a save
with the lock held is logged as a bug (the simulator stops). A factory reset or restore closes settings saves
until its restart (a late one wrote the old settings back). Drills: resilience `settings_saves`,
`reset_during_settings`, `restore_during_settings`.
**Log lines are format-checked** (2026-12-06): `record()`/`CLOCK_LOGF` carry printf attributes, and both the
firmware (`build_src_flags` -Werror=format) and the simulators stop on a value that doesn't match its text -
found a trial line passing 64-bit numbers for %lu and a "(null)" in the log. Cast to the type the text says.

### Scroll tearing (2026-10-25/26) - settled; read before touching the display link
A tear line moved through scrolling text: the panel redraws itself from its
own memory every ~15.5 ms on its own clock, and a frame sent regardless gets
caught half-sent. **Settled setup (2026-10-26):**
- SPI at **80 MHz** (Config.h TFT_SPI_HZ; the chip datasheet 8.3.2 allows a
  12.5 ns write cycle, the module sheet says 50 ns - 80 runs clean here).
- Only the X/Y/W/H **window** is sent (Display.cpp sendFrame(); the whole
  panel only while calibrating): ~15 ms per frame at 80 MHz (22.5 at 40,
  whole panel 35.8 at 40 / 23.4 at 80).
- Each frame starts **12 ms** after the panel's TE pulse (waitForTe()). The
  two tear lines then stand still in the empty bands above and below the
  letters (text cell FONT_H 72 of the 85-row window; since 2026-11-04 the
  cell is 80 rows, letters 48 tall, window 97). Tuned by eye,
  12 +-0.5 ms. Changing window position/height, speed or font can move them
  back into the text - retune with Calibration's **"Tear lines"** slider
  (saved: config `calibTearUs`, default Config.h DEFAULT_CALIB_TEAR_US;
  2026-10-27, for the new box with a larger display frame).
- **Pictures** at full window height (PICTURE_MAX_H_ROWS): up to 68 rows they
  stay clear of the lines, but look too small; the user chose 85 - their top
  and bottom edge can tear. A slow scroll (speed 2, what the parents will
  use) makes the remaining tear much less noticeable than speed 7-9.

**Hardware facts:**
- **TE wire:** FPC pin 8 (header 33) -> GPIO 12 (Config.h TFT_TE, wiring doc
  conn. 24). The pad only drives once vendor register TE_CTRL (E7h) = 0x10
  (te_out_oe, between FF=A5 / FF=00) plus the standard 0x35. Sent right after
  the panel's init it didn't take; keepTeOn() sends it between frames
  whenever TE is silent for 1 s. Pull-down on the pin: floating, it gave
  ~110 fake pulses/s. Registers are only in the chip datasheet
  `docs/hardware/NV3041A_chip_datasheet_V1.2` (pdf + text), not the module's.
- The panel scans **~272 lines per redraw** (TE mode 1: 544 pulses per
  15.5 ms), our 128 rows among them - every timing model built on "128 rows
  + blanking" was wrong. Measure, don't model.
- **QSPI** (4 data lines, ~5-6x faster) is possible, not done: D0 = SDA (FPC
  13, GPIO 10), D1 = DCX (FPC 11, GPIO 11), D2 = DB2 (FPC 19 / header 22),
  D3 = DB3 (FPC 20 / header 21); straps SPI4W/IM1/IM0 = 0/1/1 (FPC 40/39/38).
  Chip datasheet 6.3, Table 6-1-1; library: Arduino_ESP32QSPI.
- A loose Dupont wire looked exactly like an 80 MHz failure (black screen,
  backlight on, TE silent or irregular) - check wiring first.

**Tried and dropped** (git 115378b..a95a2a6): sending only changed rows
(parts of letters blinked under TE timing); the DMA bus (Arduino_ESP32SPIDMA
left the screen blank as dropped in, not investigated); the Advanced "live
SPI speed" switch (never took effect - removed).

### Picture sizes come from the display window, never a fixed number (2026-11-07)
Event pictures and replaced icons are made in the page as tall as the clock
shows a picture: the window height `calibH` (at most the screen's 128 rows;
Display.cpp `pictureMaxH()`), event pictures 3:4 wide (`setPictureSize()` in
index.html). Until then a fixed 72x96 from a prototype's narrower window -
pictures made then stay as they are (tiles take each picture's own size).
Only the Hebrew-date mark keeps its own small height (`BI_OWN_HEIGHT`).

### A reset doesn't power-cycle anything wired to the board
The BH1750 (or any peripheral) draws power from the ESP32 board's own 3.3V
regulator output, not an independent supply. A reset (button/RTS pulse)
only restarts the CPU via EN — the regulator keeps running, so the
peripheral never loses power, and a stuck I2C bus state won't clear.
**Fully unplugging the ESP32's power does fix this** (it cuts the
regulator itself), since the peripheral has nowhere else to draw from.

### Backlight: a flicker can be a half-on MOSFET module (2026-11-04)
The backlight flickered about once a second, worse over time, better after
tapping the case. Not loose wires: the LR7843 module switched only half on
(at 100%: 1.2 V from LED-K to GND instead of ~0, 45 mA instead of ~140), so
small wobbles of the 5 V/3.3 V came through. Proof: a jumper from its Load to
GND -> brighter, steady. Replaced by a "15A 400W" dual-MOSFET trigger module
(VIN+/VIN-/OUT+/OUT-, TRIG/PWM/GND): steady. Wiring: Config.h (backlight) and
the wiring document. Check: LED-K (FPC 34) to GND at 100% below 0.05 V.

### Arduino confirms new firmware by itself unless told not to
ESP-IDF's rollback only protects you if the app confirms itself *late*. The
Arduino core calls `esp_ota_mark_app_valid_cancel_rollback()` in
`initArduino()` - before `setup()` - unless the weak hook
`verifyRollbackLater()` returns true (`esp32-hal-misc.c`). Until 2026-10-17
nobody overrode it, so the clock had no rollback protection at all (an older
comment in main.cpp assumed it did). Overridden in `Updater.cpp`; don't
remove it.

### Never filter routes with the library's `ON_STA_FILTER`
It accepts only requests whose destination IP is the STA address, so every
request arriving through the clock's own AP (192.168.4.1) was rejected,
fell to `onNotFound`, got redirected to `/`, was rejected again - an endless
redirect loop (ERR_TOO_MANY_REDIRECTS). Found 2026-10-15. Use
`ON_STA_OR_SYNCED_AP_FILTER` (`WebUI.cpp`) for every new route.

### Hebcal: holiday kind is in `subcat`, not `category`
For holidays `category` is always `"holiday"`; `"fast"`, `"major"`,
`"shabbat"` etc. live in `subcat`. Comparing `category` to `"fast"` silently
never matched (2026-10-15). Hebcal also sends its own fast times as
`category:"zmanim"` items - match them by `title_orig` ("Fast begins" /
"Fast ends"), which stays English regardless of `lg=`. Tisha B'Av's begin
item sits on the eve; Yom Kippur has none (candles/havdalah cover it).
The day's Hebrew date is category `hebdate` (its date in the field `hdate`, "20 Tevet 5787") -
until 2026-11-17 the parser looked for category "hdate" and never read it. Hebcal's numbers win
(JewishDateEngine::parseHebcalDate), our wording stays; a disagreement is logged. Our own date
and sunset/tzeit calculations are checked against real Hebcal answers by
`sim/test_own_calculations_vs_hebcal.py` (21 Hebrew years day by day, 8 extreme places, 400 yahrzeit /
Hebrew-birthday dates from Hebcal's yahrzeit API for 30 Cheshvan, 30 Kislev, Adar I/II; the reference made
once by `sim/make_hebcal_reference.py` - Hebcal's zmanim answer at most 180 days at a time).

### Rain/dew slide outside Israel has a known gap (2026-11-01)
Built for Israel; abroad works except that Ashkenazim abroad get no reminder
to stop משיב הרוח at Pesach (they say nothing - the slide doesn't mention what
isn't said). Decisions and points to check: `docs/rain_dew_abroad.md`.

### Testing with the debug time offset (`POST /api/debug/time`)
The offset is saved in `config.json` and applied at boot. Since 2026-10-21 the
route also takes `{"offset": seconds}` or `{"local": "YYYY-MM-DDTHH:MM"}`
(Advanced > Debug time: shift / set to a Gregorian or Hebrew date) and makes
the clock fetch the new date's calendar right away - no restart needed for
that any more. If you do restart, first let saves finish and confirm
`config.json` is intact (`GET /api/backup`): on 2026-10-16 a test restart
was followed by an EMPTY config.json and the clock fell back to setup mode.
Saves are now temp-file-then-rename (`FileTools::writeJsonAtomic()` / `writeTextAtomic()` - every
file the clock writes whole; since 2026-11-18 checked against the length it SHOULD have: on a full
flash the old check passed a cut-off events.json, and every event was gone at the next start).
Always restore the real time (offset 0) at the end of a test.
The clock answers 409 until its first time sync after a restart (an offset
taken from its unsynced 1970 time overflowed to 1948 - 2026-10-18). Scripted
version of all this, restart via a USB reset pulse included: `sim/moments.py`.
