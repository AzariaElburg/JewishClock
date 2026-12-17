#pragma once
// The login page (Access.h), built into the firmware - like the basic update page, it works even when the
// clock's web files are broken, and it is all a browser without a login may load. Its requests: /api/login,
// /api/access/code (purpose "recover"), /api/access/check. Acts on status codes, never on the clock's words
// (it shows them): 200 = done, 429 = wait (Retry-After), anything else = the answer's text.
static const char LOGIN_PAGE[] = R"html(<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Clock - log in</title>
<style>body{font-family:sans-serif;max-width:420px;margin:30px auto;padding:0 16px}input,button{font:inherit;padding:.4em .6em}
#msg{margin-top:1em}.hidden{display:none}</style></head>
<body>
<h2>Log in</h2>
<form id="f"><p>Page password:<br><input id="pw" type="password" autocomplete="current-password" autofocus></p>
<p><button type="submit">Log in</button></p></form>
<p><a href="#" id="forgot">Forgot the password?</a></p>
<div id="rec" class="hidden"><p>A code is shown on the clock's screen now. Type it here - the page password is then turned off:</p>
<p><input id="code" inputmode="numeric" autocomplete="one-time-code"> <button id="send">Turn the password off</button></p></div>
<div id="msg"></div>
<script>
function post(path, obj) {
  return fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                       body: 'body=' + encodeURIComponent(JSON.stringify(obj)) })
    .then(function (r) { return r.text().then(function (t) { return { ok: r.ok, status: r.status, text: t }; }); });
}
function say(t) { document.getElementById('msg').textContent = t; }
document.getElementById('f').onsubmit = function (e) {
  e.preventDefault();
  post('/api/login', { password: document.getElementById('pw').value }).then(function (r) {
    if (r.ok) location.href = '/'; else say(r.text);
  }, function () { say('The clock did not answer - try again.'); });
};
document.getElementById('forgot').onclick = function (e) {
  e.preventDefault();
  post('/api/access/code', { purpose: 'recover' }).then(function (r) {
    if (r.ok) { document.getElementById('rec').classList.remove('hidden'); say(''); document.getElementById('code').focus(); }
    else say(r.text);
  }, function () { say('The clock did not answer - try again.'); });
};
document.getElementById('send').onclick = function () {
  post('/api/access/check', { code: document.getElementById('code').value }).then(function (r) {
    if (r.ok) { say('The page password is off.'); location.href = '/'; } else say(r.text);
  }, function () { say('The clock did not answer - try again.'); });
};
</script></body></html>)html";
