#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""A simple graphical page for grin_wand.py. Standard library only.

Put this file next to grin_wand.py and run:  python grin_wand_gui.py
Your browser opens a local page; Ctrl+C in the terminal stops the program.

The page only builds the command line and shows the output, so every result
comes from grin_wand.py itself. The exact command is printed above each
result, which makes the page a way to learn the command line too.

Safety: the server listens on 127.0.0.1 only, every request needs the random
key from the address, requests for another host name are refused, and only the
commands listed below can be started (never through a shell).
"""

import hmac
import http.server
import json
import os
import pathlib
import secrets
import shlex
import subprocess
import sys
import tempfile
import threading
import webbrowser

# Inside grin_wand.pyz both programs share one file, and that file is started.
WAND = pathlib.Path(__file__).resolve().parent
if not WAND.is_file():
    WAND /= "grin_wand.py"
MAX_BODY = 8 * 1024 * 1024
KEY = secrets.token_urlsafe(24)

# Field: (label, flag, kind, default). flag None = positional argument.
# kind: "text", "int", "bool" or "file" (the browser sends its content).
# A field whose label ends with "*" must be filled in.
# Command: (name, title, what it does, fields, question to confirm or None)
GROUPS = [
    ("Start", [
        ("info", "About Grin", "The Grin cat, the motto and links. No node needed.", [], None),
    ]),
    ("Chain", [
        ("tip", "Chain tip", "Height, hash and total difficulty of the newest block.", [], None),
        ("block", "One block", "One block by height or hash.",
         [("Height or hash *", None, "text", "374274"),
          ("Full JSON", "--raw", "bool", False)], None),
        ("header", "One header", "One block header by height or hash.",
         [("Height or hash *", None, "text", "374274")], None),
        ("blocks", "Block range", "A list of blocks between two heights.",
         [("From height *", None, "int", "374274"), ("To height *", None, "int", "374280"),
          ("At most", "--max", "int", "100")], None),
        ("kernel", "Find a kernel", "Find a kernel by its excess.",
         [("Excess (66 hex characters) *", None, "text", "")], None),
        ("outputs", "New outputs", "Outputs created between two heights.",
         [("From height *", None, "int", "376150"), ("To height *", None, "int", "376154")], None),
        ("utxo", "Unspent outputs", "Walk the unspent outputs. 0 means all: that takes a while.",
         [("How many", "--limit", "int", "20")], None),
        ("difficulty", "Trend and graph", "Difficulty of the latest blocks and its trend.",
         [("Blocks", "--blocks", "int", "30"), ("Draw a graph", "--graph", "bool", True)], None),
        ("reorg", "Reorg check", "Compare the tip with the last check. Use Repeat to keep watching.",
         [("Events to show", "--show", "int", "10")], None),
    ]),
    ("Transactions", [
        ("mempool", "Waiting to be mined", "Transactions waiting to be included.", [], None),
        ("push-tx", "Send transaction", "Broadcast a transaction from a JSON file.",
         [("Transaction file *", None, "file", ""),
          ("Skip Dandelion (less private)", "--fluff", "bool", False)],
         "Broadcast this transaction to the network? This cannot be undone."),
    ]),
    ("Peers", [
        ("peers", "All known peers", "Connected peers and the peer database.", [], None),
        ("peer", "Check a peer", "Is this peer online?",
         [("Address, host:port *", None, "text", ""),
          ("Ask only my node, do not connect", "--no-probe", "bool", False)], None),
        ("peerreport", "Peer report", "A table of all known peers.",
         [("Peers to contact", "--probe", "int", "5"), ("Rows at most", "--limit", "int", "100"),
          ("Locations (sends peer IPs to ip-api.com)", "--geo", "bool", False)], None),
        ("ban", "Ban a peer", "Stop your node from talking to a peer.",
         [("Address, host:port *", None, "text", "")], "Ban this peer?"),
        ("unban", "Unban a peer", "Lift a ban.",
         [("Address, host:port *", None, "text", "")], None),
    ]),
    ("My node", [
        ("status", "Sync and connections", "Sync state, tip and number of connections.", [], None),
        ("version", "Node version", "Node version and block header version.", [], None),
        ("validate", "Validate chain", "Check the chain data. This can take a long time.",
         [("Skip proofs and signatures (faster)", "--assume-valid", "bool", True)], None),
        ("compact", "Compact chain", "Remove old block data to free disk space.", [],
         "Compact the chain data of your node now?"),
    ]),
    ("Market", [
        ("price", "GRIN in BTC and USD", "GRIN price in BTC and USD from CoinGecko. No node needed.", [], None),
        ("summary", "Network summary", "Statistics from world.grin.money. No node needed.", [], None),
    ]),
]
COMMANDS = {c[0]: c for _, items in GROUPS for c in items}


def build_args(name, values):
    """Turn the values of the form into command line arguments."""
    flags, positional = [], []
    for (label, flag, kind, _), value in zip(COMMANDS[name][3], values):
        if kind == "bool":
            if value:
                flags.append(flag)
            continue
        value = str(value).strip()
        if not value:
            if label.endswith("*"):
                raise ValueError(f"Please fill in: {label.rstrip(' *')}")
            continue
        if kind == "int" and not value.isdigit():
            raise ValueError(f"{label.rstrip(' *')} must be a whole number")
        if flag:
            flags += [flag, value]
        elif value.startswith("-"):
            raise ValueError(f"{label.rstrip(' *')} cannot start with '-'")
        else:
            positional.append(value)
    return [name] + flags + positional


class Runner:
    """Runs one grin_wand.py command at a time."""

    def __init__(self):
        self.lock = threading.Lock()
        self.process = None

    def stop(self):
        process = self.process
        if process and process.poll() is None:
            process.terminate()

    def run(self, options, name, values, send):
        """Start the command and pass its output to send() as it appears."""
        values, temporary = list(values), None
        process = None
        try:
            for i, field in enumerate(COMMANDS[name][3]):
                if field[2] == "file" and str(values[i]).strip():
                    handle, temporary = tempfile.mkstemp(suffix=".json")
                    with os.fdopen(handle, "w", encoding="utf-8") as out:
                        out.write(values[i])
                    values[i] = temporary
            args = options + build_args(name, values)
            shown = subprocess.list2cmdline(args) if os.name == "nt" else shlex.join(args)
            send(f"$ python {WAND.name} {shown}\n\n")
            process = self.process = subprocess.Popen(
                [sys.executable, str(WAND)] + args, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                env=dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1"),
                encoding="utf-8", errors="replace")
            for line in process.stdout:
                send(line)
            send(f"\0{process.wait()}")
        finally:
            if process:
                if process.poll() is None:      ## the page was closed
                    process.terminate()
                process.stdout.close()
                process.wait()
            self.process = None
            if temporary:
                os.unlink(temporary)


RUNNER = Runner()


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def allowed(self, key):
        host = f"127.0.0.1:{self.server.server_port}"
        return self.headers.get("Host") == host and hmac.compare_digest(
            (key or "").encode(), KEY.encode())

    def reply(self, code, body, kind="text/plain", extra=()):
        body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in extra:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if path != "/" or not self.allowed(query[4:] if query.startswith("key=") else ""):
            self.reply(403, "Open the address printed in the terminal.")
            return
        nonce = secrets.token_urlsafe(16)
        data = json.dumps({"key": KEY, "groups": GROUPS, "wand": WAND_IMAGE}).replace("<", "\\u003c")
        policy = (f"default-src 'none'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; "
                  "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; "
                  "frame-ancestors 'none'")
        self.reply(200, PAGE.replace("@NONCE@", nonce).replace("@DATA@", data), "text/html",
                   [("Content-Security-Policy", policy), ("Referrer-Policy", "no-referrer")])

    def do_POST(self):
        size = self.headers.get("Content-Length", "")
        if not self.allowed(self.headers.get("X-Key")):
            self.reply(403, "forbidden")
            return
        if not size.isdigit() or int(size) > MAX_BODY:
            self.reply(413, "The request is too large.")
            return
        body = self.rfile.read(int(size))
        if self.path == "/stop":
            RUNNER.stop()
            self.reply(200, "ok")
            return
        try:
            request = json.loads(body)
            name, values = request["command"], request["values"]
            if self.path != "/run" or len(values) != len(COMMANDS[name][3]):
                raise ValueError("unknown command")
            build_args(name, values)            ## check the form before starting
            options = []
            for flag, key in (("--url", "url"), ("--node-dir", "dir")):
                value = str(request.get(key) or "").strip()
                if value:
                    options.append(f"{flag}={value}")
        except (ValueError, KeyError, TypeError) as exc:
            self.reply(400, str(exc))
            return
        if not WAND.is_file():
            self.reply(400, f"grin_wand.py was not found next to this file: {WAND}")
            return
        if not RUNNER.lock.acquire(blocking=False):
            self.reply(409, "Another command is still running.")
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()                  ## HTTP/1.0: ends when we close
            RUNNER.run(options, name, values, lambda text: self.wfile.write(text.encode()))
        except OSError:
            pass                                ## the browser went away
        finally:
            RUNNER.lock.release()


PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Grin wand</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style nonce="@NONCE@">
:root { color-scheme:dark; --bg:#0c0c0c; --ink:#cccccc; --muted:#8c8c8c; --line:#3a3a3a; --accent:#f9f11a; }
* { box-sizing:border-box; }
body, button, input, pre { font:14px/1.4 "Cascadia Mono",Consolas,Menlo,"DejaVu Sans Mono",monospace; }
body { margin:0; height:100vh; display:grid; grid-template:auto 1fr / 310px 1fr;
  background:var(--bg); color:var(--ink); }
header { grid-column:1/3; display:flex; flex-wrap:wrap; gap:6px 24px; align-items:center;
  padding:12px 18px; border-bottom:3px double var(--line); }
header b { color:var(--accent); font-weight:400; margin-right:auto; }
nav { overflow:auto; padding:8px 10px 20px; border-right:1px solid var(--line); }
h2 { margin:14px 8px 2px; font-size:14px; font-weight:400; color:var(--accent); }
h2::before { content:"## "; }
button, input { color:inherit; background:none; border:0; border-radius:0; }
button { cursor:pointer; padding:3px 2px; }
button:disabled { color:#5c5c5c; cursor:default; }
button:not(:disabled):hover { color:var(--bg); background:var(--ink); }
:focus-visible { outline:1px solid var(--accent); }
nav button { display:grid; grid-template-columns:12ch 1fr; width:100%; text-align:left; padding:2px 8px; }
nav button span { color:var(--muted); }
nav button:hover span { color:inherit; }
nav button[aria-current=true], nav button[aria-current=true]:hover { color:var(--bg); background:var(--accent); }
nav button[aria-current=true] span { color:inherit; }
main { min-width:0; min-height:0; display:flex; flex-direction:column; padding:14px 20px; }
h1 { margin:0; font-size:20px; font-weight:400; color:var(--accent); }
#about { margin:2px 0 10px; color:var(--muted); }
input:not([type=checkbox]) { border-bottom:1px solid var(--muted); padding:3px 4px; caret-color:var(--accent); }
input::placeholder { color:var(--muted); opacity:1; }
input[type=checkbox] { appearance:none; margin:0; cursor:pointer; }
input[type=checkbox]::before { content:"[ ]"; }
input[type=checkbox]:checked::before { content:"[x]"; color:var(--accent); }
input[type=checkbox]:disabled { opacity:.4; }
input::file-selector-button { font:inherit; color:var(--accent); background:none; border:0; cursor:pointer; }
#form label { display:grid; grid-template-columns:32ch minmax(0,72ch); align-items:center; margin:4px 0; }
#form label.check { display:flex; gap:1ch; }
.row { display:flex; flex-wrap:wrap; gap:6px 14px; align-items:center; margin:8px 0;
  padding:6px 0; border:solid var(--line); border-width:1px 0; }
.row button::before { content:"[ "; } .row button::after { content:" ]"; }
.row .gap { margin-left:auto; }
#run:not(:disabled) { color:var(--accent); } #run:not(:disabled):hover { color:var(--bg); background:var(--accent); }
#seconds { width:8ch; }
pre { flex:1; min-height:120px; margin:0; overflow:auto; padding:4px 0; line-height:1.3; }
/* The picture has a black background: "lighten" makes it blend in. */
img { mix-blend-mode:lighten; }
header b { display:flex; align-items:center; gap:16px; }
header img { height:46px; margin:-12px 0 -12px 12px; transform:rotate(42deg); }
pre { position:relative; }
pre img { position:absolute; top:3em; left:62ch; height:36em; }
pre .cmd { color:var(--accent); }
#state { margin-top:6px; color:var(--muted); } #state::before { content:"-- "; }
@media (max-width:760px) {
  body { display:block; height:auto; } nav { border:0; } #form label { grid-template-columns:1fr; }
  pre { min-height:50vh; } }
</style></head><body>
<header><b><img id="logo" alt="">grin_wand</b>
<label>Node address <input id="url" placeholder="found automatically" size="22"></label>
<label>Node folder <input id="dir" placeholder="found automatically" size="26"></label></header>
<nav id="nav" aria-label="Commands"></nav>
<main><h1 id="title"></h1><p id="about"></p><form id="form"></form>
<div class="row"><button id="run" type="submit" form="form">Run</button>
<button id="stop" type="button" disabled>Stop</button>
<label><input type="checkbox" id="repeat"> Repeat every</label>
<input id="seconds" type="number" min="5" max="86400" value="60" aria-label="Seconds"> s
<button class="gap" id="copy" type="button">Copy output</button></div>
<pre id="out" tabindex="0" aria-label="Output"></pre><div id="state" role="status">Ready</div></main>
<script nonce="@NONCE@">
const DATA = @DATA@, $ = id => document.getElementById(id), saved = {};
let current = null, inputs = [], running = false, stopped = false, timer = 0;

function el(tag, props, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children); return node;
}
function cancelRepeat() {
  clearTimeout(timer); timer = 0;
  if (!running) $('stop').disabled = true;
}
function choose(command, button) {
  if (running) { $('state').textContent = 'Stop the running command first.'; return; }
  cancelRepeat();
  if (current) saved[current[0]] = inputs.map(i => i.type === 'checkbox' ? i.checked : i.type === 'file' ? '' : i.value);
  current = command;
  const [name, title, about, fields, question] = command;
  for (const b of $('nav').querySelectorAll('button')) b.setAttribute('aria-current', b === button);
  $('title').textContent = name + ' -- ' + title; $('about').textContent = about;
  $('repeat').checked = false; $('repeat').disabled = !!question;  // never repeat these by themselves
  inputs = fields.map(([label, , kind, value], n) => {
    const input = el('input', {type: {bool: 'checkbox', file: 'file', int: 'number'}[kind] || 'text'});
    if (saved[name]) value = saved[name][n];
    if (kind === 'bool') input.checked = value; else if (kind !== 'file') input.value = value;
    if (kind === 'int') input.min = 0;
    input.required = label.endsWith('*') && kind !== 'bool';
    return input;
  });
  $('form').replaceChildren(...fields.map(([label, , kind], n) => kind === 'bool'
    ? el('label', {className: 'check'}, inputs[n], label) : el('label', {}, label, inputs[n])));
  $('out').textContent = ''; $('state').textContent = 'Ready';
}
async function run(event) {
  if (event) event.preventDefault();
  if (running) return;
  cancelRepeat();
  const values = await Promise.all(inputs.map(i => i.type === 'checkbox' ? i.checked
    : i.type === 'file' ? (i.files[0] ? i.files[0].text() : '') : i.value));
  if (running || (current[4] && !confirm(current[4]))) return;
  running = true; stopped = false;
  $('run').disabled = true; $('stop').disabled = false; $('state').textContent = 'Running...';
  const out = $('out'); out.textContent = '';
  let code = null, message = '';
  try {
    const reply = await fetch('/run', {method: 'POST', headers: {'X-Key': DATA.key},
      body: JSON.stringify({command: current[0], values, url: $('url').value, dir: $('dir').value})});
    if (!reply.ok) message = await reply.text();
    else {
      const reader = reply.body.pipeThrough(new TextDecoderStream()).getReader();
      for (let part; !(part = await reader.read()).done;) {
        const end = part.value.indexOf('\0'), text = end < 0 ? part.value : part.value.slice(0, end);
        if (end >= 0) code = Number(part.value.slice(end + 1));
        const follow = out.scrollTop > 0 && out.scrollTop + out.clientHeight >= out.scrollHeight - 20;
        if (!out.childNodes.length) {  // the first line is the command itself
          const cut = text.indexOf('\n') + 1;
          out.append(el('span', {className: 'cmd', textContent: text.slice(0, cut)}), text.slice(cut));
        } else out.append(text);
        if (follow) out.scrollTop = out.scrollHeight;
      }
    }
  } catch (error) { message = 'No connection. Is grin_wand_gui.py still running?'; }
  if (current[0] === 'info' && code === 0) out.append(el('img', {src: DATA.wand, alt: ''}));
  running = false; $('run').disabled = false; $('stop').disabled = true;
  let state = stopped ? 'Stopped' : message || (code === 0 ? 'Done' : 'Finished with code ' + code);
  if ($('repeat').checked && !stopped && !message) {
    const seconds = Math.min(86400, Math.max(5, Number($('seconds').value) || 60));
    timer = setTimeout(run, seconds * 1000); $('stop').disabled = false;
    state += ', next run in ' + seconds + ' s';
  }
  $('state').textContent = state;
}
$('form').onsubmit = run;
$('stop').onclick = () => {
  stopped = true; $('repeat').checked = false; cancelRepeat();
  if (running) fetch('/stop', {method: 'POST', headers: {'X-Key': DATA.key}}).catch(() => {});
  else $('state').textContent = 'Stopped';
};
$('repeat').onchange = () => { if (!$('repeat').checked && timer) $('stop').click(); };
$('copy').onclick = () => navigator.clipboard.writeText($('out').textContent)
  .then(() => $('state').textContent = 'Output copied', () => $('state').textContent = 'Copying was refused by the browser');
for (const [title, commands] of DATA.groups) {
  $('nav').append(el('h2', {textContent: title}));
  for (const command of commands) {
    const button = el('button', {type: 'button', textContent: command[0]});
    button.append(el('span', {textContent: command[1]}));
    button.onclick = () => choose(command, button);
    $('nav').append(button);
  }
}
$('nav').querySelector('button').click();
run();
$('logo').src = DATA.wand;
</script></body></html>
"""


def main():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    address = f"http://127.0.0.1:{server.server_port}/?key={KEY}"
    print(f"Grin wand page: {address}\nPress Ctrl+C to stop.", flush=True)
    if "--no-browser" not in sys.argv[1:]:
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        RUNNER.stop()


# The wand from the grin_wand banner (WebP, base64).
WAND_IMAGE = "data:image/webp;base64," + """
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
PmVztMv0JjDm3OJDJvavtoJTj0SHnsTagmAAAAA=
""".replace("\n", "")


if __name__ == "__main__":
    main()
