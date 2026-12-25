/**
 * JewishClock update emails (2026-11-27) - a Google Apps Script web app in the Gmail account that sends
 * them (jewishclock.updates@gmail.com). A clock tells it "I installed version X" or "the update to X failed";
 * it emails that clock's owner. No list anyone keeps: each clock registers itself, its owner confirms the
 * address with a code sent there. Nothing secret in this file; its web address is in the clock's Config.h.
 *
 * Deployed as: Deploy > New deployment > Web app, Execute as: Me, Who has access: Anyone.
 * Storage: the script's own Script Properties (no spreadsheet).
 *
 * The clock POSTs JSON; every answer is JSON {ok: true, ...} or {ok: false, error: CODE} (a web app always
 * answers HTTP 200 - the clock reads `error`):
 *   {action:"register", clockId, email, name?}  -> a code mailed to `email`          {ok, minutes}
 *   {action:"confirm",  clockId, code, name?}   -> the address confirmed for clockId {ok, key, email}
 *   {action:"notify",   clockId, key, result:"installed"|"failed", version, from?, name?}
 *                       (What's new: read here from the version's release on the public update feed - never
 *                       the clock's words, so nobody can put text of their own into an email to the owner)
 *   {action:"status",   clockId, key, name?}    -> {ok} = emails still go out (the clock asks daily)
 *   {action:"stop",     clockId, key}           -> no more emails for that clock
 *   {action:"peek",     clockId}                -> {ok, code}: the code waiting for clockId - only when it was
 *                       sent to this script's own account (its +tags): the live test reads its own code
 * Errors: bad_request, bad_email, blocked (the address asked never to get our emails), rate, no_code, expired,
 * wrong_code (+ triesLeft), bad_key, busy, server,
 * stopped (+ how: "link" | "clock" | "expired" - stopped since, the key was this clock's);
 * rate / busy / server also carry retryAfter (seconds): nothing more from that clock before then.
 * clockId: 16 hex characters, random, made once by the clock and kept secret (2.3.0: no longer from its
 * chip's address, which its Wi-Fi broadcasts). key: what "confirm" gave. Links carry neither.
 * name: the clock's own name (its Wi-Fi's) - in the emails, so two clocks of one owner are told apart.
 * Every email but the stop notice has a "Stop these emails" link (GET ?stop=linkId&t=token): a page with
 * a Stop button - a link alone stops nothing (mail scanners open links). A stop, either way, is emailed.
 * Every code email has a "Never email this address again" link (GET ?block=mailboxId&t=token): a page with
 * that button, and Undo. The mailbox counts (mailbox_()); emails always go to the address as typed.
 * Once a day (a time trigger made by authorize(), calling daily()): a clock silent SILENT_DAYS -> its
 * owner emailed once, and again when it is back; unheard EXPIRE_DAYS -> removed, warned EXPIRE_WARN_DAYS
 * before.
 *
 * Every function a page could call (google.script.run calls any top-level function without a trailing
 * "_") is either an entry point or ends with "_": only doGet, doPost, stopFromLink, blockFromLink, daily
 * (does nothing if it ran in the last 20 hours) and authorize are open.
 */

const LIMITS = {
  CODE_MINUTES: 30,          // a code is good this long
  CODE_KEPT_HOURS: 24,       // an expired code is still known this long (a late one is "expired", not "no code")
  CODE_TRIES: 5,             // wrong codes before it is void
  CODES_PER_EMAIL_DAY: 3,    // codes to one address a day (anyone may ask - this keeps it from being a spam tool)
  CODES_PER_CLOCK_DAY: 5,    // codes one clock may ask for a day
  CODES_PER_DAY: 10,         // codes in all a day (one family's clocks; keeps a flood of made-up clocks from using up Gmail's quota)
  NOTIFY_PER_CLOCK_DAY: 4,   // update emails one clock may send a day
  STATUS_PER_CLOCK_DAY: 6,   // status questions one clock may ask a day (it asks once)
  MAIL_RESERVE: 10,          // codes are sent only while Gmail's daily quota has more than this left
  STOPPED_KEPT_DAYS: 60,     // a stopped clock is told so this long (it asks daily)
  WAIT_MARGIN_PERCENT: 10,   // a wait for a limit to start again: this much longer ...
  WAIT_MARGIN_MIN_S: 60,     // ... and at least this - never "on the first moment"
  NOTE_LINES: 30, NOTE_CHARS: 300, NAME_CHARS: 40,
  SILENT_DAYS: 3,            // a clock not heard from this long: its owner emailed (the user, 2026-11-28) - and when back
  EXPIRE_DAYS: 90,           // not heard from this long: its registration removed
  EXPIRE_WARN_DAYS: 7,       // ... its owner warned this long before
  DAILY_MIN_HOURS: 20,       // daily() does its round at most this often (anyone could call it)
};
// The public update feed (Config.h UPDATE_FEED_REPO): each release carries "whats-new.txt" (utils/github_release.py)
// Asked in order, the first that has the file wins. Only Config.h's since 2026-12-18: the retired feed (2.2.2, the
// bridge) is private now - an anonymous fetch can't read it.
const FEED_REPOS = ['AzariaElburg/JewishClock'];
const SENDER = 'JewishClock Updates';
const DAY_MS = 24 * 3600 * 1000;

// ── web entry points ──────────────────────────────────────────────────────────

function doPost(e) {
  let req;
  try { req = JSON.parse(e.postData.contents); } catch (x) { return reply_({ ok: false, error: 'bad_request' }); }
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(20000)) return reply_(withWait_({ ok: false, error: 'busy' }));
  try {
    tidy_();
    switch (req && req.action) {
      case 'register': return reply_(withWait_(register_(req)));
      case 'confirm': return reply_(withWait_(confirm_(req)));
      case 'notify': return reply_(withWait_(notify_(req)));
      case 'status': return reply_(withWait_(status_(req)));
      case 'stop': return reply_(withWait_(stopByKey_(req)));
      case 'peek': return reply_(peek_(req));
      default: return reply_({ ok: false, error: 'bad_request' });
    }
  } catch (x) {
    console.error(x);
    // Gmail's own daily limit (MailApp: "Service invoked too many times for one day") is a "rate" too
    const rate = /too many times/i.test(String(x && x.message));
    return reply_(withWait_(rate ? { ok: false, error: 'rate', retryAfter: quotaWaitS_() } : { ok: false, error: 'server' }));
  } finally {
    lock.releaseLock();
  }
}

// The "Stop these emails" link: a page that asks first. Mail programs and scanners open the links in an
// email by themselves (Outlook's Safe Links, spam filters) - a link that stopped at once could be pressed
// by a machine. The button calls stopFromLink().
function doGet(e) {
  const p = (e && e.parameter) || {};
  if (p.block) return page_(blockPage_(String(p.block), String(p.t || '')));
  const id = p.stop && validId_(p.stop) ? props_().getProperty('link:' + p.stop) : null;
  const c = id && p.t ? getJson_('clock:' + id) : null;
  let body;
  if (!p.stop) body = '<p>This link is not valid.</p>';
  else if (!c) body = '<p>This clock sends no update emails.</p>';
  else if (p.t !== stopToken_(id, c.since)) body = '<p>This link is not valid any more.</p>';
  else {
    body = '<p>Stop the update emails from the JewishClock' + esc_(label_(c)) + '?</p>' +
      '<p><button id="b" style="font:inherit;padding:.5em 1.5em">Stop these emails</button></p><p id="r"></p>' +
      '<script>document.getElementById("b").onclick = function () { this.disabled = true;' +
      ' google.script.run.withSuccessHandler(function (t) { document.getElementById("r").textContent = t; })' +
      '.withFailureHandler(function () { document.getElementById("r").textContent = "Something went wrong - try again later."; })' +
      '.stopFromLink(' + JSON.stringify(p.stop) + ', ' + JSON.stringify(p.t) + '); };</script>';
  }
  return page_(body);
}

function page_(body) {
  return HtmlService.createHtmlOutput('<div style="font:16px sans-serif;max-width:40em;margin:2em auto">' + body + '</div>')
    .setTitle('JewishClock update emails');
}

function stopFromLink(linkId, t) {   // the stop page's button (google.script.run)
  if (!validId_(linkId)) return 'This link is not valid.';
  const lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    const id = props_().getProperty('link:' + linkId);
    const c = id && getJson_('clock:' + id);
    if (!c) return 'This clock sends no update emails.';
    if (String(t) !== stopToken_(id, c.since)) return 'This link is not valid any more.';   // id: the clock's, from its link name
    stopClock_(id, c, 'link');
    return 'Done: this clock will not send update emails any more. To get them again, enter an email ' +
           'address in the clock\'s Settings.';
  } finally {
    lock.releaseLock();
  }
}

// "Never email this address again" (every code email - the user, 2026-11-28: an address someone else typed
// asks us to stop, and we do): a page with the button, then Undo (a real owner who pressed it by mistake).
// The link names the mailbox by a hash (mailboxId_()), signed - only the email's reader has it.
function blockPage_(h, t) {
  if (!/^[0-9a-f]{16}$/.test(h) || t !== blockToken_(h)) return '<p>This link is not valid.</p>';
  const blocked = !!props_().getProperty('block:' + h);
  const ask = blocked ? 'This address gets no emails from JewishClock.' : 'Never send emails from JewishClock to this address again?';
  const btn = function (id, label, on) {
    return '<button id="' + id + '" style="font:inherit;padding:.5em 1.5em;margin-right:1em" data-on="' + on + '">' + label + '</button>';
  };
  return '<p id="q">' + ask + '</p><p>' +
    btn('b', 'Never email this address again', 1) + btn('u', 'Undo: allow emails again', 0) + '</p><p id="r"></p>' +
    '<script>function show(blocked) { document.getElementById("b").style.display = blocked ? "none" : "";' +
    ' document.getElementById("u").style.display = blocked ? "" : "none"; }' +
    'show(' + blocked + ');' +
    '["b","u"].forEach(function (id) { document.getElementById(id).onclick = function () { var on = this.dataset.on === "1"; this.disabled = true;' +
    ' google.script.run.withSuccessHandler(function (t) { document.getElementById("r").textContent = t;' +
    ' document.getElementById("q").textContent = ""; document.getElementById(id).disabled = false; show(on); })' +
    '.withFailureHandler(function () { document.getElementById("r").textContent = "Something went wrong - try again later."; })' +
    '.blockFromLink(' + JSON.stringify(h) + ', ' + JSON.stringify(t) + ', on); }; });</script>';
}

function blockFromLink(h, t, on) {   // the block page's buttons (google.script.run)
  h = String(h);
  if (!/^[0-9a-f]{16}$/.test(h) || String(t) !== blockToken_(h)) return 'This link is not valid.';
  const lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    if (on) {
      setJson_('block:' + h, { at: Date.now() });
      return 'Done: no JewishClock will email this address again. Changed your mind? Press Undo.';
    }
    props_().deleteProperty('block:' + h);
    return 'Done: a JewishClock may ask to email this address again (with a code, as before).';
  } finally {
    lock.releaseLock();
  }
}

// ── actions ──────────────────────────────────────────────────────────────────

function register_(req) {
  const id = req.clockId;
  if (!validId_(id)) return { ok: false, error: 'bad_request' };
  const email = String(req.email || '').trim().toLowerCase();
  if (!validEmail_(email)) return { ok: false, error: 'bad_email' };
  if (props_().getProperty('block:' + mailboxId_(email))) return { ok: false, error: 'blocked' };   // asked never again
  if (MailApp.getRemainingDailyQuota() <= LIMITS.MAIL_RESERVE) return { ok: false, error: 'rate', retryAfter: quotaWaitS_() };
  // counted by the mailbox, not the spelling: name+1@, n.a.m.e@gmail.com are the same inbox (else anyone
  // could flood one person with codes by varying the tag)
  // The day's total first: a flood of made-up clocks and addresses then writes no counters of its own
  // (the script's storage and its daily writes are limited too)
  if (!counted_('code-all', LIMITS.CODES_PER_DAY) ||
      !counted_('code-email:' + mailboxId_(email), LIMITS.CODES_PER_EMAIL_DAY) ||
      !counted_('code-clock:' + id, LIMITS.CODES_PER_CLOCK_DAY)) return { ok: false, error: 'rate' };
  const code = String(100000 + parseInt(Utilities.getUuid().replace(/-/g, '').slice(0, 8), 16) % 900000);
  setJson_('pending:' + id, { email: email, code: code, until: Date.now() + LIMITS.CODE_MINUTES * 60000, tries: 0 });
  const name = label_({ name: clockName_(req.name) });
  send_(email, 'Your JewishClock code: ' + code, [
    'Someone asked to get update emails from a JewishClock' + name + ' at this address.',
    '',
    'The code is: ' + code,
    '',
    'To confirm it, within ' + LIMITS.CODE_MINUTES + ' minutes: open the clock\'s page in a browser, go to',
    'Settings > Clock software > Update emails, type the code into the Code box and press Confirm.',
    'If this wasn\'t you, ignore this email: nothing happens without the code.',
  ], null, blockLink_(email));
  return { ok: true, minutes: LIMITS.CODE_MINUTES };
}

function confirm_(req) {
  const id = req.clockId;
  if (!validId_(id)) return { ok: false, error: 'bad_request' };
  const p = getJson_('pending:' + id);
  if (!p) return { ok: false, error: 'no_code' };
  if (Date.now() > p.until) {
    props_().deleteProperty('pending:' + id);
    return { ok: false, error: 'expired' };
  }
  if (String(req.code || '').trim() !== p.code) {
    p.tries++;
    if (p.tries >= LIMITS.CODE_TRIES) props_().deleteProperty('pending:' + id);
    else setJson_('pending:' + id, p);
    return { ok: false, error: 'wrong_code', triesLeft: Math.max(0, LIMITS.CODE_TRIES - p.tries) };
  }
  props_().deleteProperty('pending:' + id);
  props_().deleteProperty('stopped:' + id);
  const old = getJson_('clock:' + id);
  const key = Utilities.getUuid().replace(/-/g, '') + Utilities.getUuid().replace(/-/g, '');
  const rec = { email: p.email, keyHash: hash_(key), since: Date.now(), seen: Date.now(), name: clockName_(req.name) };
  setJson_('clock:' + id, rec);
  props_().setProperty('link:' + linkId_(id), id);   // the stop link names the clock by this, never its id
  if (old && old.email !== p.email) {
    send_(old.email, 'JewishClock update emails now go to another address', [
      'Update emails for your JewishClock' + label_(rec) + ' now go to another email address, as asked in the clock\'s Settings.',
      'This address gets no more of them.',
      'If you did not ask for this, change the address back in the clock\'s Settings.',
    ]);
  }
  send_(p.email, 'JewishClock update emails are set up', [
    'From now on this address gets an email when your JewishClock' + label_(rec) + ' installs a new version, or when an update does not work.',
  ], stopLink_(id, rec.since));
  return { ok: true, key: key, email: p.email };
}

function notify_(req) {
  const k = clockByKey_(req);
  if (k.error) return k.error;
  const rec = k.rec;
  const version = String(req.version || '');
  const from = String(req.from || '');
  // a release (2.3.0) or a build between releases (2.3.0-5-g1a2b3c4) - the clock's own version names
  const VER = /^\d+\.\d+\.\d+(-[0-9A-Za-z.-]{1,40})?$/;
  if (!VER.test(version) || (from && !VER.test(from)) ||
      (req.result !== 'installed' && req.result !== 'failed')) return { ok: false, error: 'bad_request' };
  if (MailApp.getRemainingDailyQuota() < 1) return { ok: false, error: 'rate', retryAfter: quotaWaitS_() };
  if (!counted_('notify:' + k.id, LIMITS.NOTIFY_PER_CLOCK_DAY)) return { ok: false, error: 'rate' };
  heard_(k.id, rec, req);
  const notes = req.result === 'installed' ? whatsNew_(version) : [];
  const clock = 'Your JewishClock' + label_(rec);
  let subject, lines;
  if (req.result === 'installed') {
    subject = clock + ' now runs version ' + version;
    lines = [clock + ' installed version ' + version + ' and works properly. You don\'t need to do anything.'];
    if (notes.length) lines = lines.concat(['', 'What\'s new in ' + version + ':'], notes.map(function (l) { return '- ' + l; }));
  } else {
    subject = 'JewishClock' + label_(rec) + ': the update to version ' + version + ' did not work';
    lines = [clock + ' tried to install version ' + version + ', but it did not work properly, so the clock ' +
             'went back to ' + (from ? 'version ' + from : 'its previous version') + ' by itself. Nothing was lost.',
             '',
             'The clock shows a note about it on its screen until it is marked as seen on the clock\'s settings page.',
             'Please tell whoever looks after the clock.'];
  }
  send_(rec.email, subject, lines, stopLink_(k.id, rec.since));
  return { ok: true };
}

// A release's What's new lines: its "whats-new.txt" on the public update feed (first line the version, then
// one line per item - utils/web_files.py whats_new_text()). Only releases (x.y.z) have one; a build between
// releases gets none. Kept once read; a failed read is tried again an hour later. [] when there are none.
function whatsNew_(version) {
  if (!/^\d+\.\d+\.\d+$/.test(version)) return [];
  const cached = getJson_('wn:' + version);
  if (cached && (cached.lines.length || Date.now() < cached.at + 3600000)) return cached.lines;
  let lines = [];
  for (let i = 0; i < FEED_REPOS.length && !lines.length; i++) {
    try {
      const r = UrlFetchApp.fetch('https://github.com/' + FEED_REPOS[i] + '/releases/download/v' + version + '/whats-new.txt',
                                  { muteHttpExceptions: true, followRedirects: true });
      if (r.getResponseCode() === 200) {
        const all = r.getContentText('UTF-8').split('\n').map(function (l) { return plain_(l, LIMITS.NOTE_CHARS); });
        if (all[0] === version) lines = all.slice(1).filter(function (l) { return l; }).slice(0, LIMITS.NOTE_LINES);
      }
    } catch (x) {
      console.error(x);
    }
  }
  setJson_('wn:' + version, { lines: lines, at: Date.now() });
  return lines;
}

// The live test (utils/mail_script/test_live.py) registers this script's own account with a +tag and reads
// the code here - nobody else's code is ever given out: only one sent to this account's own mailbox.
function peek_(req) {
  if (!validId_(req.clockId)) return { ok: false, error: 'bad_request' };
  const p = getJson_('pending:' + req.clockId);
  const own = mailbox_(Session.getEffectiveUser().getEmail() || '');
  if (!p || !own || mailbox_(p.email) !== own) return { ok: false, error: 'no_code' };
  return { ok: true, code: p.code };
}

function status_(req) {   // the clock's daily question: do my emails still go out?
  const k = clockByKey_(req);
  if (k.error) return k.error;
  if (!counted_('status:' + k.id, LIMITS.STATUS_PER_CLOCK_DAY)) return { ok: false, error: 'rate' };
  heard_(k.id, k.rec, req);
  return { ok: true };
}

function stopByKey_(req) {
  const k = clockByKey_(req);
  if (k.error) return k.error.error === 'stopped' ? { ok: true } : k.error;   // stopped already: done
  stopClock_(k.id, k.rec, 'clock');
  return { ok: true };
}

// ── helpers ──────────────────────────────────────────────────────────────────

// The clock a request's key belongs to ({id, rec}), or the answer to give ({error}): a key of a clock
// stopped since says so (only its own key learns it), any other is bad_key.
function clockByKey_(req) {
  const id = req.clockId;
  if (!validId_(id)) return { error: { ok: false, error: 'bad_request' } };
  const kh = req.key ? hash_(String(req.key)) : '';
  const rec = getJson_('clock:' + id);
  if (rec && kh && kh === rec.keyHash) return { id: id, rec: rec };
  const gone = getJson_('stopped:' + id);
  if (gone && kh && kh === gone.keyHash) return { error: { ok: false, error: 'stopped', how: gone.how } };
  return { error: { ok: false, error: 'bad_key' } };
}

// No more emails for this clock - and its owner told: a stop they didn't make (by mistake, or someone
// else's) doesn't go unnoticed. The clock learns it at its next question (stopped).
function stopClock_(id, rec, how) {
  props_().deleteProperty('clock:' + id);
  props_().deleteProperty('link:' + linkId_(id));
  setJson_('stopped:' + id, { keyHash: rec.keyHash, how: how, at: Date.now() });
  const what = how === 'link'
    ? 'Someone pressed "Stop these emails" in an email from your JewishClock' + label_(rec) + '.'
    : how === 'expired'
      ? 'Your JewishClock' + label_(rec) + ' has not been in touch since ' + day_(rec.seen || rec.since) + ', so its update emails were ended.'
      : 'Update emails for your JewishClock' + label_(rec) + ' were stopped in the clock\'s Settings.';
  try {
    if (MailApp.getRemainingDailyQuota() > 0) {
      // general words only: the clock's settings page may name and place things differently by then
      const again = 'open the clock\'s settings page, enter this email address where update emails are set up, and type in the code we then send to it.';
      if (how === 'expired') {   // the user, 2026-11-29: the removal is emailed too, and says the address is removed
        send_(rec.email, 'JewishClock update emails ended - this address was removed', [
          what + ' This address has been removed and will get no more update emails.',
          '',
          'To get them again: once the clock is on the internet again, ' + again,
        ]);
      } else {
        send_(rec.email, 'JewishClock update emails stopped', [
          what + ' This address will get no more update emails.',
          '',
          'If that wasn\'t you, or you want them again: ' + again,
        ]);
      }
    }
  } catch (x) {
    console.error(x);   // stopped all the same
  }
}

// The clock was heard from (its daily status, an update email): when, its name (renamed: its emails say the
// new one), and - silent before - its owner told it is back.
function heard_(id, rec, req) {
  const name = clockName_(req.name);
  if (name) rec.name = name;
  const wasSilent = rec.silentSent;
  rec.seen = Date.now();
  delete rec.silentSent;
  delete rec.expiryWarned;
  setJson_('clock:' + id, rec);
  if (wasSilent) {
    try {
      send_(rec.email, 'Your JewishClock' + label_(rec) + ' is back in touch', [
        'Your JewishClock' + label_(rec) + ' is in touch again (it had not been since ' + day_(wasSilent.since) + '). You don\'t need to do anything.',
      ], stopLink_(id, rec.since));
    } catch (x) {
      console.error(x);   // heard all the same
    }
  }
}

// Once a day (the trigger authorize() makes): every clock's last contact. Silent SILENT_DAYS: its owner
// emailed once; EXPIRE_DAYS - EXPIRE_WARN_DAYS: warned; EXPIRE_DAYS: removed (and told). Open to
// google.script.run like every function without "_", so a round runs at most every DAILY_MIN_HOURS.
function daily() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(20000)) return 'busy';
  try {
    const last = Number(props_().getProperty('dailyRan') || 0);
    if (Date.now() < last + LIMITS.DAILY_MIN_HOURS * 3600000) return 'ran already';
    props_().setProperty('dailyRan', String(Date.now()));
    tidy_();
    const all = props_().getProperties();
    Object.keys(all).forEach(function (k) {
      if (k.indexOf('clock:') !== 0) return;
      try {
        checkSilent_(k.slice(6), JSON.parse(all[k]));
      } catch (x) {
        console.error(x);   // the next clock all the same
      }
    });
    return 'done';
  } finally {
    lock.releaseLock();
  }
}

function checkSilent_(id, rec) {
  const seen = rec.seen || rec.since, quiet = Date.now() - seen;
  if (MailApp.getRemainingDailyQuota() < 1) return;   // tomorrow
  if (quiet >= LIMITS.EXPIRE_DAYS * DAY_MS) { stopClock_(id, rec, 'expired'); return; }
  const removal = day_(seen + LIMITS.EXPIRE_DAYS * DAY_MS);
  const stop = stopLink_(id, rec.since);
  if (quiet >= (LIMITS.EXPIRE_DAYS - LIMITS.EXPIRE_WARN_DAYS) * DAY_MS && !rec.expiryWarned) {
    rec.expiryWarned = Date.now();
    setJson_('clock:' + id, rec);
    send_(rec.email, 'Your JewishClock' + label_(rec) + ': update emails end on ' + removal, [
      'Your JewishClock' + label_(rec) + ' has not been in touch since ' + day_(seen) + '.',
      'If it is not in touch by ' + removal + ', its update emails end. Once it is on the internet again before then, they go on by themselves.',
    ], stop);
  } else if (quiet >= LIMITS.SILENT_DAYS * DAY_MS && !rec.silentSent) {
    rec.silentSent = { at: Date.now(), since: seen };
    setJson_('clock:' + id, rec);
    send_(rec.email, 'Your JewishClock' + label_(rec) + ' has not been in touch', [
      'Your JewishClock' + label_(rec) + ' has not been in touch since ' + day_(seen) + '.',
      'It may be switched off, or without internet. When it is in touch again, you get an email.',
      'If it stays out of touch until ' + removal + ', its update emails end.',
    ], stop);
  }
}

function day_(ms) { return Utilities.formatDate(new Date(ms), Session.getScriptTimeZone(), 'd MMMM yyyy'); }

function label_(rec) { return rec && rec.name ? ' "' + rec.name + '"' : ''; }

// A clock's name is letters and digits (StringTools::normalize on the clock): anything else is not a clock's
// - dropped, so nobody can put their own words into an email we send to someone else.
function clockName_(s) { const n = String(s == null ? '' : s).trim(); return /^[A-Za-z0-9]{1,40}$/.test(n) ? n : ''; }

// Every "not now" answer says how long to wait (retryAfter, seconds) - the clock asks nothing before
// then (the user, 2026-11-28: a server's waits are obeyed). A limit's wait is the moment it starts again
// plus a margin (the user: never "on the first moment" - clocks, time zones and leap seconds slip):
// Gmail's quota 24 h after the window's first email (quotaWaitS_()), our own counters at their day's end
// (UTC). Busy half a minute, a failure of ours 5 minutes.
function withWait_(r) {
  if (r.ok || r.retryAfter) return r;
  if (r.error === 'rate') {
    const now = new Date();
    const next = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() + 1);
    r.retryAfter = withMargin_((next - now.getTime()) / 1000);
  } else if (r.error === 'busy') r.retryAfter = 30;
  else if (r.error === 'server') r.retryAfter = 300;
  return r;
}

// Gmail's daily quota "resets 24 hours after the first request" (Apps Script quotas page, read
// 2026-11-28) - not at midnight: the window starts with the first email after the last one ended.
function quotaWaitS_() {
  const w = Number(props_().getProperty('mailWindow') || 0);
  const end = w && Date.now() < w + DAY_MS ? w + DAY_MS : Date.now() + DAY_MS;
  return withMargin_((end - Date.now()) / 1000);
}

function withMargin_(s) {
  return Math.ceil(s + Math.max(LIMITS.WAIT_MARGIN_MIN_S, s * LIMITS.WAIT_MARGIN_PERCENT / 100));
}

function reply_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

// Plain text and HTML both (2026-11-27: plain text alone was wrapped by Hotmail before a ">", which then
// looked like a quoted reply): paragraphs, "- " lines as a list, the stop link a real link.
function send_(to, subject, lines, stop, block) {
  let body = lines.join('\n');
  if (stop) body += '\n\n--\nTo stop these emails: ' + stop;
  if (block) body += '\n\n--\nNot you? Never email this address again: ' + block;
  let html = '', list = false;
  lines.forEach(function (l) {
    const item = l.indexOf('- ') === 0;
    if (item && !list) { html += '<ul>'; list = true; }
    if (!item && list) { html += '</ul>'; list = false; }
    if (item) html += '<li>' + esc_(l.slice(2)) + '</li>';
    else if (l) html += '<p>' + esc_(l) + '</p>';
  });
  if (list) html += '</ul>';
  if (stop) html += '<p style="color:#777;font-size:13px;margin-top:2em"><a href="' + esc_(stop) + '" style="color:#777">Stop these emails</a></p>';
  if (block) html += '<p style="color:#777;font-size:13px;margin-top:2em">Not you? <a href="' + esc_(block) + '" style="color:#777">Never email this address again</a></p>';
  html = '<div style="font:15px/1.5 Segoe UI,Arial,sans-serif;color:#222;max-width:40em">' + html + '</div>';
  MailApp.sendEmail({ to: to, subject: subject, body: body, htmlBody: html, name: SENDER });
  const w = Number(props_().getProperty('mailWindow') || 0);   // the quota window (quotaWaitS_())
  if (!w || Date.now() >= w + DAY_MS) props_().setProperty('mailWindow', String(Date.now()));
}

function esc_(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function stopLink_(id, since) {
  return ScriptApp.getService().getUrl() + '?stop=' + linkId_(id) + '&t=' + stopToken_(id, since);
}

// The clock as a link names it: from its id, which a link never shows (a forwarded email would give it away)
function linkId_(id) { return hex_(Utilities.computeHmacSha256Signature('link|' + id, secret_(), Utilities.Charset.UTF_8)).slice(0, 16); }
function mailboxId_(email) { return hash_(mailbox_(email)).slice(0, 16); }
function blockToken_(h) { return hex_(Utilities.computeHmacSha256Signature('block|' + h, secret_(), Utilities.Charset.UTF_8)).slice(0, 32); }
function blockLink_(email) {
  const h = mailboxId_(email);
  return ScriptApp.getService().getUrl() + '?block=' + h + '&t=' + blockToken_(h);
}

function stopToken_(id, since) {   // a new registration makes older links void
  const sig = Utilities.computeHmacSha256Signature(id + '|' + since, secret_(), Utilities.Charset.UTF_8);
  return hex_(sig).slice(0, 32);
}

function secret_() {
  let s = props_().getProperty('secret');
  if (!s) {
    s = Utilities.getUuid() + Utilities.getUuid();
    props_().setProperty('secret', s);
  }
  return s;
}

function counted_(name, max) {   // today's count of `name` raised by one, unless it is at `max` already
  const k = 'n:' + today_() + ':' + name;
  const n = parseInt(props_().getProperty(k) || '0', 10);
  if (n >= max) return false;
  props_().setProperty(k, String(n + 1));
  return true;
}

// Yesterday's counters go; a code a day after it expired (until then a late one is "expired"); a
// stopped clock's note after STOPPED_KEPT_DAYS.
function tidy_() {
  const t = 'n:' + today_() + ':';
  const now = Date.now();
  const all = props_().getProperties();
  Object.keys(all).forEach(function (k) {
    try {
      if (k.indexOf('n:') === 0 && k.indexOf(t) !== 0) props_().deleteProperty(k);
      else if (k.indexOf('pending:') === 0 && JSON.parse(all[k]).until + LIMITS.CODE_KEPT_HOURS * 3600000 < now) props_().deleteProperty(k);
      else if (k.indexOf('stopped:') === 0 && JSON.parse(all[k]).at + LIMITS.STOPPED_KEPT_DAYS * DAY_MS < now) props_().deleteProperty(k);
    } catch (x) {
      props_().deleteProperty(k);
    }
  });
}

// The mailbox an address reaches: lower case, without a +tag; Gmail's without dots too.
function mailbox_(email) {
  const e = String(email).trim().toLowerCase(), at = e.lastIndexOf('@');
  if (at < 1) return e;
  let local = e.slice(0, at).split('+')[0], domain = e.slice(at + 1);
  if (domain === 'googlemail.com') domain = 'gmail.com';
  if (domain === 'gmail.com') local = local.replace(/\./g, '');
  return local + '@' + domain;
}

function validId_(id) { return typeof id === 'string' && /^[0-9a-f]{16}$/.test(id); }
function validEmail_(s) { return s.length <= 254 && /^[^\s@<>()",;:]+@[^\s@<>()",;:]+\.[a-z]{2,}$/.test(s); }
function plain_(s, max) { return String(s == null ? '' : s).replace(/[\u0000-\u001f\u007f"]/g, ' ').trim().slice(0, max); }
function today_() { return Utilities.formatDate(new Date(), 'UTC', 'yyyy-MM-dd'); }
function props_() { return PropertiesService.getScriptProperties(); }
function getJson_(k) { const v = props_().getProperty(k); return v ? JSON.parse(v) : null; }
function setJson_(k, v) { props_().setProperty(k, JSON.stringify(v)); }
function hash_(s) { return hex_(Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, s, Utilities.Charset.UTF_8)); }
function hex_(bytes) { return bytes.map(function (b) { return ('0' + (b & 0xff).toString(16)).slice(-2); }).join(''); }

// Run once from the editor (Run > authorize): Google asks for permission to send mail as this account.
function authorize() {
  console.log('mail quota left today: ' + MailApp.getRemainingDailyQuota());
  console.log('web app address: ' + ScriptApp.getService().getUrl());
  FEED_REPOS.forEach(function (repo) {
    console.log('feed ' + repo + ' reachable: ' + UrlFetchApp.fetch('https://github.com/' + repo, { muteHttpExceptions: true }).getResponseCode());
  });
  // daily(), once a day - made once (run again: still one)
  if (!ScriptApp.getProjectTriggers().some(function (t) { return t.getHandlerFunction() === 'daily'; })) {
    ScriptApp.newTrigger('daily').timeBased().everyDays(1).atHour(9).create();
    console.log('daily trigger made');
  }
  // clocks registered before their stop links had link names
  const all = props_().getProperties();
  Object.keys(all).forEach(function (k) { if (k.indexOf('clock:') === 0) props_().setProperty('link:' + linkId_(k.slice(6)), k.slice(6)); });
}
