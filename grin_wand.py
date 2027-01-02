#!/usr/bin/env python3
r"""author: Anynomous + Lumo AI, # SPDX-License-Identifier: Apache-2.0`.
grin_wand.py is a dependency-free magic wand for the Grin node API v2
(JSON-RPC 2.0), plus a P2P liveness probe, a network-wide peer report
(markdown/geo/map), a CoinGecko price lookup, a network summary fetch,
a difficulty viewer, a live reorg monitor with an animated chain ribbon
(main chain + orphaned side chains), fork diagrams, a depth chart, and a
decorative ASCII info screen.

A Grin node serves two namespaces on one HTTP port (mainnet 3413, testnet 13413):

    /v2/foreign   public chain data + tx broadcast   (secret: .foreign_api_secret)
    /v2/owner     node status, peers, maintenance    (secret: .api_secret)

Both use HTTP Basic auth with the user name "grin" and the content of the
secret file as password. Secret files live in the node directory, right
next to server.toml. Every reply wraps the application result as
{"Ok": ...} or {"Err": ...}; this tool unwraps it and raises on "Err".

Node directory and URL defaults, in order of precedence:
    1. --url / --node-dir on the command line
    2. environment: GRIN_NODE_URL / GRIN_HOME / GRIN_CHAIN
    3. server.toml in the CURRENT directory (if present, the API address
       is read from [server] api_http_addr)
    4. the per-user node directory: ~/.grin/<chain>  -- grin uses the home
       folder on every operating system; Path.home() resolves it per-OS
       (C:\Users\<name> on Windows, /home/<name> on Linux, /Users/<name>
       on macOS), so no manual OS branching is needed.

Graphical page: `python grin_wand.py --gui` opens the commands as forms in
your browser (served on 127.0.0.1 only, standard library only).

Commands, grouped the same way as `python grin_wand.py help` prints them:

## GRIN NODE OWNER API
    status                       sync state, tip, connections
    peers                        connected + known peers
    validate [--assume-valid]    verify chain state
    compact                      compact chain state
    ban / unban <addr:port>      peer list maintenance

## GRIN NODE FOREIGN API
    tip                          fork tip
    version                      node + block header version
    block <h|hash> [--raw]       one block by height or hash
    header <h|hash>              just the header
    blocks <a> <b>               block/header range
    kernel <excess-hex>          locate a kernel
    outputs <a> <b>              outputs created in a height range
    pmmr <start> [end]           PMMR indices for a height range
    utxo [--limit N] [--sum]     walk unspent outputs
    mempool                      pool sizes + unconfirmed txs
    push-tx <tx.json> [--fluff]  broadcast a transaction
    difficulty [--blocks N] [--graph]
                                 network difficulty: tip total + recent
                                 per-block trend; --graph draws a one-line
                                 Unicode sparkline of the per-block values

## EXTRA FUNCTIONALITY
    peer <addr:port>             is one specific peer online? (P2P handshake)
    peerreport                   all peers: version/height/online, markdown
                                 table; --geo adds country/coords, --map FILE
                                 writes an interactive HTML map (MapLibre GL
                                 + OpenFreeMap tiles, no API key)
    raw <method> [json-params]   call any method directly (--api foreign|owner)
    price                        grin price in BTC and USD from CoinGecko
                                 (no node needed)
    summary                      curated network stats from world.grin.money;
                                 compares our tip against the network tip
                                 when a node is reachable
    reorg                        watch the chain tip for reorgs.
                                 --watch runs LIVE until Ctrl+C: repolls at
                                 --watch <seconds> (default 60) and repaints
                                 the terminal with a dashboard -- a chain
                                 ribbon that grows one glyph per new block
                                 (1 = main chain, 2/3/... = orphaned side
                                 chains), the event list, per-event digit
                                 fork diagrams and a '#' depth chart.
                                 Without --watch it runs ONE cycle and exits
                                 (cron-friendly). State persists in a JSON
                                 file either way.
    info                         ASCII art of the Grin cat + motto + links
    help [command]               grouped overview, or the manual of one command

Every command's --help ends with a usage example and the equivalent raw curl
call on ONE line (multi-line backslash continuations break on Windows
shells when pasted). The curl line is generated for the platform you are
on:
  * Windows: curl.exe (PowerShell's `curl` is a PowerShell alias for
    Invoke-WebRequest, which has no -u option), the secret read with
    PowerShell's $(Get-Content ...). The JSON body is PIPED into curl's
    stdin ('{"jsonrpc":...}' | curl.exe ... --data-binary '@-') instead of
    being passed as an argument: PowerShell 5.1 strips every embedded
    double quote from arguments handed to native programs (so --data
    '{...}' arrives as {jsonrpc:...} and the node answers 'Invalid request
    body: key must be a string'), while PowerShell 7.3+ passes arguments
    verbatim (so backslash-escaping \" breaks there). The stdin pipe works
    identically on every PowerShell version.
  * elsewhere: plain curl with $(cat ...) and --data '{...}'.
The secret path in the curl line comes from the same node-directory
discovery this tool uses at runtime (--node-dir / server.toml /
~/.grin/<chain>), so the example always points at the file the tool would
actually read.

Chain-data examples use real mainnet values taken from grin-rfc 0007
(node API v2): block 374274, header hash of block 374336, the coinbase
kernel excess at height 374557, outputs of heights 376150..376154.
Only the standard library is used.
"""

from __future__ import annotations

import argparse
import base64
import html
import http.client
import ipaddress
import json
import os
import pathlib
import random
import re
import socket
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

###############################
## Configuration and constants
###############################

## Chain selection for directory discovery and the P2P probe.
GRIN_CHAIN = os.environ.get("GRIN_CHAIN", "main")

## Fallback URL when neither the environment nor a server.toml says otherwise.
URL_FALLBACK = "http://127.0.0.1:3413"

## Per network: folder name below ~/.grin and the default API address.
NETWORK_CHAIN = {"mainnet": "main", "testnet": "test", "floonet": "floo"}
NETWORK_URL = {"mainnet": URL_FALLBACK, "testnet": "http://127.0.0.1:13413",
               "floonet": "http://127.0.0.1:13413"}
NETWORK_DEFAULT = {c: n for n, c in NETWORK_CHAIN.items()}.get(GRIN_CHAIN, "mainnet")

SECRET_FILES = {"owner": ".api_secret", "foreign": ".foreign_api_secret"}


def find_server_toml():
    r"""Locate the node's server.toml the same way grin itself does: current
    directory first, then the per-user node directory. GRIN_HOME overrides
    the latter. Path.home() already resolves to the OS-specific home
    folder (C:\Users\<name> / /home/<name> / /Users/<name>)."""
    candidates = [pathlib.Path.cwd() / "server.toml"]
    if os.environ.get("GRIN_HOME"):
        candidates.append(pathlib.Path(os.environ["GRIN_HOME"]) / "server.toml")
    candidates.append(pathlib.Path.home() / ".grin" / GRIN_CHAIN / "server.toml")
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def read_api_addr(toml_path):
    """Pull [server] api_http_addr = "127.0.0.1:3413" out of server.toml --
    the one setting this tool needs. A targeted regex avoids a TOML
    dependency on Python < 3.11 (tomllib only ships with 3.11+)."""
    try:
        text = toml_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = re.search(r'(?m)^\s*api_http_addr\s*=\s*["\']([^"\']+)["\']', text)
    return match.group(1).strip() if match else None


def discover_defaults():
    """Default node directory and API URL from server.toml when it can be
    found; documented fallbacks otherwise. --url / --node-dir always win."""
    toml_path = find_server_toml()
    if toml_path is not None:
        addr = read_api_addr(toml_path)
        if addr:
            url = addr if addr.startswith("http") else "http://" + addr
            return toml_path.parent, url.rstrip("/")
    return pathlib.Path.home() / ".grin" / GRIN_CHAIN, NETWORK_URL[NETWORK_DEFAULT]


def network_defaults(network):
    """Node directory and API URL of ANOTHER network than the default one.
    Only its own per-user folder counts: a server.toml in the current
    directory or GRIN_HOME belongs to the default network."""
    node_dir = pathlib.Path.home() / ".grin" / NETWORK_CHAIN[network]
    addr = read_api_addr(node_dir / "server.toml")
    url = addr or NETWORK_URL[network]
    return node_dir, (url if url.startswith("http") else "http://" + url).rstrip("/")


DEFAULT_DIR, DEFAULT_URL = discover_defaults()
if os.environ.get("GRIN_NODE_URL"):
    DEFAULT_URL = os.environ["GRIN_NODE_URL"]

## P2P wire constants (from grin p2p/src/msg.rs, types.rs, handshake.rs).
P2P_MAGIC = {"mainnet": bytes([97, 61]),    ## 0x61 0x3d
             "testnet": bytes([83, 59]),    ## 0x53 0x3b
             "floonet": bytes([73, 43])}    ## 0x49 0x2b
P2P_PORT = {"mainnet": 3414, "testnet": 13414, "floonet": 15001}

T_ERROR = 0
T_HAND = 1
T_SHAKE = 2
T_PING = 3
T_PONG = 4
T_BANREASON = 18

P2P_HEADER_LEN = 11                          ## magic[2] + type[1] + len[u64 BE]
P2P_MAX_BODY = 4 * 1024 * 1024

P2P_BAN_REASONS = {0: "None", 1: "BadBlock", 2: "BadCompactBlock",
                   3: "BadBlockHeader", 4: "BadTxHashSet", 5: "ManualBan",
                   6: "FraudHeight", 7: "BadHandshake"}

CAP_HEADER_HIST = 1
CAP_TXHASHSET_HIST = 2
CAP_PEER_LIST = 4
CAP_TX_KERNEL_HASH = 8
CAP_PIBD_HIST = 16
CAP_BLOCK_HIST = 32
CAP_PIBD_HIST_1 = 64
P2P_CAP_DEFAULT = (CAP_HEADER_HIST | CAP_TXHASHSET_HIST | CAP_PEER_LIST
                   | CAP_TX_KERNEL_HASH | CAP_PIBD_HIST | CAP_PIBD_HIST_1)

## Field widths measured against a live mainnet node (handshake calibration):
## ProtocolVersion serialises in 4 bytes, user_agent length prefix in 8 bytes.
P2P_VERSION_WIDTH = 4
P2P_STRLEN_WIDTH = 8

## Keep short: the receiver caps the whole Hand at 128 bytes.
P2P_USER_AGENT = "MW/Grin p2p-probe"

## Mainnet genesis (height 0), fallback when no node is reachable for params.
MAINNET_GENESIS = "40adad0aec27797b48840aa9e00472015c21baea118ce7a2ff1a82c0f8f5bf82"
TESTNET_GENESIS = "edc758c1370d43e1d733f70f58cf187c3be8242830429b1676b89fd91ccf2dab"
GENESIS = {"mainnet": MAINNET_GENESIS, "testnet": TESTNET_GENESIS}

## Free IP geolocation used by `peerreport --geo`. Batch endpoint, no key.
## Sending peer IPs there shares publicly-known node addresses with a third
## party -- that is why --geo is opt-in.
IPAPI_BATCH_URL = ("http://ip-api.com/batch"
                   "?fields=status,message,country,city,lat,lon,isp,query")
IPAPI_BATCH_SIZE = 100       ## max per request
IPAPI_RATE_NOTE = "ip-api.com batch allows ~15 requests/minute"

## CoinGecko public price endpoint (no API key needed for occasional calls).
## grin's CoinGecko id is simply 'grin'; we always show BTC and USD.
COINGECKO_PRICE_URL = ("https://api.coingecko.com/api/v3/simple/price"
                       "?ids=grin&vs_currencies=btc,usd&include_24hr_change=true")

## Community network summary. Observed response schema (2026-12):
##   updated             unix timestamp of the site's last sample (omitted in
##                       our output: the user knows when they ran the command)
##   tip_height          network tip height
##   current_hashrate    network hashrate in GPS (graphs per second)
##   current_difficulty  current network difficulty
##   current_kernels     total kernel count in the chain
##   current_outputs     total output count in the chain
##   current_mempool     transactions waiting in the mempool
##   current_utxo        unspent output count
SUMMARY_URL = "https://world.grin.money/api/summary"

## Reorg monitor: state file and limits. Tips are kept to bound the file;
## REORG_MAX_DEPTH caps how deep the header walk-back searches (1 day of
## blocks on mainnet). REORG_GRAPH_LEAD/CAP shape the fork diagrams.
## REORG_WATCH_DEFAULT is the poll interval (seconds) of `reorg --watch`;
## mainnet produces about one block per minute, so 60 tracks every block.
## The ribbon (live chain drawing) keeps REORG_RIBBON_KEEP heights in the
## state file and draws the last REORG_RIBBON_WINDOW of them.
REORG_STATE_DEFAULT = "grin_reorgs.json"
REORG_KEEP_TIPS = 512
REORG_MAX_DEPTH = 1440
REORG_GRAPH_LEAD = 5     ## surviving blocks drawn before the fork point
REORG_GRAPH_CAP = 20     ## max glyphs drawn per branch line
REORG_BAR_WIDTH = 30     ## max characters in a depth bar (number stays exact)
REORG_WATCH_DEFAULT = 60
REORG_RIBBON_WINDOW = 80 ## glyphs drawn in the live chain ribbon
REORG_RIBBON_KEEP = 600  ## ribbon heights retained in the state file

## Side-chain glyphs beyond the first reorg: depth numbering made visible.
_BRANCH_MARKS = "23456789ABCDEFGHJK"

## Sparkline glyphs for `difficulty --graph`: eight ascending Unicode block
## characters, one per value, scaled between min and max of the series.
SPARK_LEVELS = "▁▂▃▄▅▆▇█"

## Real mainnet values for examples (source: grin-rfc 0007, node API v2).
EXAMPLE_BLOCK_HEIGHT = 374274
EXAMPLE_BLOCK_HASH = "000001e16cb374e38c979c353a0aaffbf5b939da7688f69ad99efda6c112ea9b"
EXAMPLE_HEADER_HASH = "00000100c54dcb7a9cbb03aaf55da511aca2c98b801ffd45046b3991e4f697f9"
EXAMPLE_KERNEL_EXCESS = "09c868a2fed619580f296e91d2819b6b3ae61ab734bf3d9c3eafa6d9700f00361b"
EXAMPLE_OUTPUT_RANGE = (376150, 376154)

## Basemap for the interactive HTML map written by `peerreport --map`.
## Why not OpenStreetMap or CARTO raster tiles: OSM's own tile servers
## require a Referer header and serve an "App access blocked" placeholder to
## pages opened from disk (file:// -> no Referer); CARTO's raster basemaps now
## render an "API key required" watermark without a key. OpenFreeMap
## (openfreemap.org) is a free, MIT-licensed, self-hostable vector tile
## service that needs no account, no key and no cookies -- just a style URL
## for MapLibre GL JS, which loads from unpkg CDN like Leaflet did. Each
## style name below is a ready-made style on the public OpenFreeMap instance.
MAP_STYLES = {
    "liberty":  "https://tiles.openfreemap.org/styles/liberty",
    "bright":   "https://tiles.openfreemap.org/styles/bright",
    "positron": "https://tiles.openfreemap.org/styles/positron",
    "dark":     "https://tiles.openfreemap.org/styles/dark",
    "fiord":    "https://tiles.openfreemap.org/styles/fiord",
}
MAP_STYLE_DEFAULT = "liberty"
## Exact version with checksums: the browser refuses a changed file. When
## updating, recompute both hashes (openssl dgst -sha384 -binary | base64).
MAPLIBRE_JS = "https://unpkg.com/maplibre-gl@5.24.2/dist/maplibre-gl.js"
MAPLIBRE_JS_HASH = "sha384-X6kbdejl82fAIaiA17OIV7LfhWyT6rQvwuUjE6h1+vcrMM+DMjVkzy6lgHDrNksF"
MAPLIBRE_CSS = "https://unpkg.com/maplibre-gl@5.24.2/dist/maplibre-gl.css"
MAPLIBRE_CSS_HASH = "sha384-uTttxo/aOKbdE5RlD/SPzSDoDmNvGlUYPjONi2MN/b7c9HPSvW07OIuyP7uL6jxK"


class GrinError(RuntimeError):
    """Transport failure, JSON-RPC error, or an application-level {"Err": ...}."""


###############################
## JSON-RPC client (GrinRPC)
###############################

def _is_loopback(url):
    host = urllib.parse.urlsplit(url).hostname or ""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host.lower() == "localhost"


_WARNED = set()


def _warn_once(text):
    if text not in _WARNED:
        _WARNED.add(text)
        print(f"warning: {text}", file=sys.stderr)


class GrinRPC:
    """Tiny JSON-RPC 2.0 client for one Grin node API namespace."""

    def __init__(self, api: str = "foreign", url: str = DEFAULT_URL,
                 node_dir=pathlib.Path(DEFAULT_DIR), timeout: float = 60.0):
        if api not in SECRET_FILES:
            raise ValueError("api must be 'owner' or 'foreign'")
        self.url = url.rstrip("/") + f"/v2/{api}"
        self.timeout = timeout
        self._id = 0
        self._auth = None
        secret = pathlib.Path(node_dir) / SECRET_FILES[api]
        foreign_host = not _is_loopback(url) and url.rstrip("/") != DEFAULT_URL.rstrip("/")
        if secret.is_file() and foreign_host and str(node_dir) == str(DEFAULT_DIR):
            ## The automatically found secret belongs to the local node.
            _warn_once(f"the local node's secret is not sent to {url}; pass "
                       "--node-dir with that node's secret files if it needs one")
        elif secret.is_file():
            if foreign_host and url.lower().startswith("http://"):
                _warn_once(f"the secret is sent to {url} unencrypted")
            token = secret.read_text().strip()
            self._auth = "Basic " + base64.b64encode(f"grin:{token}".encode()).decode()

    def call(self, method: str, params=None):
        """POST one JSON-RPC request and return the unwrapped result."""
        self._id += 1
        payload = {
            "jsonrpc": "2.0",
            "method": method,
            "params": [] if params is None else params,
            "id": self._id,
        }
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self._auth:
            headers["Authorization"] = self._auth
        req = urllib.request.Request(self.url, data=json.dumps(payload).encode(),
                                     headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                reply = json.load(resp)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode(errors="replace")[:300]
            raise GrinError(f"HTTP {exc.code} {exc.reason} from {self.url}: {body}") from None
        except urllib.error.URLError as exc:
            raise GrinError(f"cannot reach {self.url}: {exc.reason}") from None
        except (OSError, http.client.HTTPException, ValueError) as exc:
            ## Dropped connection, read timeout or broken reply: these are not
            ## wrapped in URLError, and callers only expect GrinError.
            raise GrinError(f"no valid reply from {self.url} ({method}): {exc}") from None

        if "error" in reply:  ## protocol-level error: unknown method, bad params
            raise GrinError(f"JSON-RPC error from {method}: {reply['error']}")
        result = reply.get("result")
        if isinstance(result, dict):
            if "Ok" in result:
                return result["Ok"]
            if "Err" in result:
                raise GrinError(f"{method} -> {result['Err']}")
        return result


###############################
## Practical helpers (chain data)
###############################

def iter_unspent_outputs(rpc: GrinRPC, page: int = 1000, include_proof: bool = False):
    """Yield every unspent output, paging through the output PMMR.
    get_unspent_outputs returns OutputListing:
        {"highest_index": N, "last_retrieved_index": M, "outputs": [...]}
    start_index is a PMMR index, not an offset, so the next page starts at
    last_retrieved_index + 1. Keep include_proof=False unless you need the
    rangeproof: it multiplies the response size."""
    start = 0
    while True:
        res = rpc.call("get_unspent_outputs", [start, None, page, include_proof])
        outs = res.get("outputs") or []
        yield from outs
        last = res.get("last_retrieved_index")
        highest = res.get("highest_index")
        if not outs or last is None or highest is None or last >= highest:
            return
        start = last + 1


def block_ref_to_params(ref: str):
    """Build the [height, hash, commit] triple get_block / get_header expect."""
    if ref.isdigit():
        return [int(ref), None, None]
    return [None, ref, None]


def block_difficulty(foreign: GrinRPC, height, total_difficulty):
    """Per-block difficulty = total_difficulty delta vs the previous block.
    The node API header carries only the cumulative total_difficulty (there
    is NO per-block 'difficulty' field), so a block's own difficulty is
    TD(h) - TD(h-1), the amount it added to the running total; for the
    genesis block it is TD(0). Returns None when the values are missing."""
    if height is None or total_difficulty is None:
        return None
    height = int(height)
    td = int(total_difficulty)
    if height == 0:
        return td
    prev = foreign.call("get_header", [height - 1, None, None]) or {}
    prev_td = prev.get("total_difficulty")
    if prev_td is None:
        return None
    return td - int(prev_td)


def split_host_port(addr: str, default_port=None):
    """'70.50.33.130:3414' -> ('70.50.33.130', 3414); '[::1]:3414' works too.
    Without a port, default_port is used if given; raises on bad input."""
    bare_ipv6 = addr.count(":") > 1 and not addr.startswith("[")
    if default_port is not None and (":" not in addr or addr.endswith("]")
                                     or bare_ipv6):
        return addr.strip("[]"), default_port
    host, _, port = addr.rpartition(":")
    host = host.strip("[]")
    if not host or not port.isdigit():
        raise ValueError(f"expected host:port, got {addr!r}")
    return host, int(port)


def iso_utc(epoch):
    """Unix timestamp -> 'YYYY-MM-DD HH:MM:SS UTC' (empty for 0/None)."""
    if not epoch:
        return ""
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(int(epoch)))


def sparkline(values):
    """One-line graph of a numeric series: one Unicode block glyph per value
    (SPARK_LEVELS, lowest to highest), linearly scaled between the series'
    own min and max. Stdlib-only, no terminal escape codes: it is plain text
    that pastes into a chat, a log file or a README. If every value is equal
    the series is drawn flat at the middle level rather than all-bottom."""
    if not values:
        return ""
    lo, hi = min(values), max(values)
    span = hi - lo
    steps = len(SPARK_LEVELS) - 1
    chars = []
    for v in values:
        if span == 0:
            idx = steps // 2
        else:
            idx = int(round((v - lo) / span * steps))
        chars.append(SPARK_LEVELS[idx])
    return "".join(chars)


###############################
## Peer liveness: Grin P2P handshake ping
###############################
## Self-contained: talks the binary P2P protocol to a peer's P2P port. Nothing
## here touches the JSON-RPC classes above. ONLINE is decided at TCP-accept
## time; the handshake outcome and Pong are reported as characteristics.


class ProbeStop(Exception):
    """Protocol conversation ended early; carries a machine tag plus human text."""

    def __init__(self, tag, human):
        super().__init__(human)
        self.tag = tag
        self.human = human


def p2p_enc_uint(value, width):
    return int(value).to_bytes(width, "big")


def p2p_enc_addr(host, port):
    """PeerAddr: 0x00 | ipv4[4] | port[u16], or 0x01 | ipv6[16] | port[u16]."""
    ip = ipaddress.ip_address(host)
    if ip.version == 4:
        return b"\x00" + ip.packed + struct.pack(">H", port)
    return b"\x01" + ip.packed + struct.pack(">H", port)


def p2p_pack_message(magic, msg_type, body):
    return magic + bytes([msg_type]) + struct.pack(">Q", len(body)) + body


def p2p_pack_hand(params):
    """Hand = version[4] | capabilities[u32] | nonce[u64] | difficulty[u64]
    | sender_addr | receiver_addr | user_agent[len-prefixed] | genesis[32]."""
    ua = params["user_agent"].encode("utf-8")
    return b"".join([
        p2p_enc_uint(params["version"], P2P_VERSION_WIDTH),
        p2p_enc_uint(params["capabilities"], 4),
        p2p_enc_uint(params["nonce"], 8),
        p2p_enc_uint(params["difficulty"], 8),
        p2p_enc_addr(*params["sender"]),
        p2p_enc_addr(*params["receiver"]),
        p2p_enc_uint(len(ua), P2P_STRLEN_WIDTH),
        ua,
        bytes.fromhex(params["genesis"]),
    ])


def p2p_pack_ping(difficulty, height):
    """Ping/Pong body = total_difficulty[u64] | height[u64]."""
    return p2p_enc_uint(difficulty, 8) + p2p_enc_uint(height, 8)


def p2p_parse_ping_pong(body):
    return {"total_difficulty": int.from_bytes(body[0:8], "big"),
            "height": int.from_bytes(body[8:16], "big")}


def p2p_parse_shake(body):
    r_pos = 0

    def take(n):
        nonlocal r_pos
        if r_pos + n > len(body):
            raise ValueError("Shake body too short")
        out = body[r_pos:r_pos + n]
        r_pos += n
        return out

    shake = {"version": int.from_bytes(take(P2P_VERSION_WIDTH), "big"),
             "capabilities": int.from_bytes(take(4), "big"),
             "total_difficulty": int.from_bytes(take(8), "big")}
    ua_len = int.from_bytes(take(P2P_STRLEN_WIDTH), "big")
    ua = take(ua_len).decode("utf-8")
    shake["genesis"] = take(32).hex()
    if r_pos != len(body):
        raise ValueError("trailing bytes in Shake body")
    shake["user_agent"] = ua
    return shake


def p2p_recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None   ## orderly close by the peer
        buf += chunk
    return bytes(buf)


def p2p_recv_message(sock, magic):
    head = p2p_recv_exact(sock, P2P_HEADER_LEN)
    if head is None:
        raise ProbeStop("CLOSED_BY_PEER", "connection closed by the peer")
    if head[:2] != magic:
        raise ProbeStop("NOT_A_GRIN_NODE",
                        f"wrong magic {head[:2].hex()} (expected {magic.hex()}): "
                        "the port is occupied by a non-Grin service")
    msg_type = head[2]
    msg_len = struct.unpack(">Q", head[3:11])[0]
    if msg_len > P2P_MAX_BODY:
        raise ProbeStop("MALFORMED", f"msg_len {msg_len} exceeds sanity cap")
    body = p2p_recv_exact(sock, msg_len)
    if body is None:
        raise ProbeStop("CLOSED_BY_PEER", "connection closed mid-message")
    return msg_type, body


def p2p_ban_text(body):
    if len(body) >= 4:
        code = int.from_bytes(body[:4], "big", signed=True)
        return P2P_BAN_REASONS.get(code, f"unknown({code})")
    return "incomplete"


def p2p_read_shake(sock, params):
    seen = 0
    while True:
        msg_type, body = p2p_recv_message(sock, params["magic"])
        if msg_type == T_SHAKE:
            shake = p2p_parse_shake(body)
            if shake["genesis"].lower() != params["genesis"].lower():
                raise ProbeStop("WRONG_NETWORK",
                                f"peer genesis {shake['genesis'][:16]}..., ours "
                                f"{params['genesis'][:16]}...: other network or fork")
            return shake
        if msg_type == T_BANREASON:
            raise ProbeStop("BANNED", f"peer banned us: {p2p_ban_text(body)}")
        if msg_type == T_ERROR:
            raise ProbeStop("REJECTED", f"peer sent Error message: {body[:64].hex()}")
        seen += 1
        if seen > 8:
            raise ProbeStop("NO_SHAKE", "no Shake after 8 messages")


def p2p_exchange_ping(sock, params, timeout):
    """Send Ping, wait for Pong. Answers the peer's own Ping politely if one
    arrives while we are waiting."""
    started = time.monotonic()
    sock.sendall(p2p_pack_message(params["magic"], T_PING,
                                  p2p_pack_ping(params["difficulty"], params["height"])))
    deadline = started + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ProbeStop("NO_PONG", "no Pong within the timeout")
        sock.settimeout(remaining)
        msg_type, body = p2p_recv_message(sock, params["magic"])
        if msg_type == T_PONG:
            return p2p_parse_ping_pong(body), time.monotonic() - started
        if msg_type == T_PING:
            sock.sendall(p2p_pack_message(params["magic"], T_PONG,
                                          p2p_pack_ping(params["difficulty"],
                                                        params["height"])))
        elif msg_type == T_BANREASON:
            raise ProbeStop("BANNED", f"peer banned us: {p2p_ban_text(body)}")
        elif msg_type == T_ERROR:
            raise ProbeStop("REJECTED", f"peer sent Error message: {body[:64].hex()}")


def peer_chain_params(args):
    """Genesis/height/difficulty for the Hand. Uses the node if reachable;
    falls back to the built-in genesis constant and zeros otherwise, with
    warnings. Explicit --genesis/--height/--difficulty always win."""
    warnings = []
    genesis, height, difficulty = args.genesis, args.height, args.difficulty
    if genesis is None or height is None or difficulty is None:
        try:
            foreign = GrinRPC("foreign", args.url, args.node_dir)
            tip = foreign.call("get_tip") or {}
            if height is None:
                height = int(tip.get("height") or 0)
            if difficulty is None:
                difficulty = int(tip.get("total_difficulty") or 0)
            if genesis is None:
                if height == 0 and tip.get("last_block_pushed"):
                    genesis = tip["last_block_pushed"]
                else:
                    header = foreign.call("get_header", [0, None, None]) or {}
                    genesis = header.get("hash")
        except GrinError as exc:
            warnings.append(f"node params unavailable ({exc}); using fallbacks")
    if genesis is None:
        genesis = GENESIS.get(args.network)
        if genesis is None:
            raise ValueError(f"no built-in genesis hash for {args.network}: "
                             "start the node or pass --genesis")
        warnings.append(f"using built-in {args.network} genesis constant")
    if height is None:
        height = 0
    if difficulty is None:
        difficulty = 0
    for w in warnings:
        print(f"warning: {w}", file=sys.stderr)
    return {"genesis": genesis, "height": height, "difficulty": difficulty}


def p2p_probe(addr, args):
    """Live P2P check of one peer. Returns a dict; never raises for network
    conditions. tcp ACCEPTED = the port answered (peer is online); handshake
    and Pong characterise how responsive the node is."""
    host, port = split_host_port(addr, P2P_PORT[args.network])
    magic = P2P_MAGIC[args.network]
    params_base = peer_chain_params(args)
    out = {"addr": addr, "tcp": None, "handshake": None, "pong": None,
           "connection": None, "peer_info": {}}

    try:
        sock = socket.create_connection((host, port), timeout=args.timeout)
    except ConnectionRefusedError:
        out.update(tcp="REFUSED",
                   connection="connection refused: host up, nothing on the P2P port")
        return out
    except (socket.timeout, TimeoutError):
        out.update(tcp="NO_RESPONSE",
                   connection="no response to connection attempt: host down, "
                              "firewall DROP, or overloaded")
        return out
    except OSError as exc:
        out.update(tcp="HOST_UNREACHABLE", connection=f"host unreachable ({exc})")
        return out

    out["tcp"] = "ACCEPTED"
    sock.settimeout(args.timeout)
    params = dict(params_base, magic=magic, version=2,
                  capabilities=P2P_CAP_DEFAULT, user_agent=P2P_USER_AGENT,
                  nonce=random.getrandbits(64) or 1)
    shake = None
    try:
        try:
            local, remote = sock.getsockname(), sock.getpeername()
            hand = dict(params, sender=(local[0], local[1]),
                        receiver=(remote[0], remote[1]))
            sock.sendall(p2p_pack_message(magic, T_HAND, p2p_pack_hand(hand)))
            shake = p2p_read_shake(sock, params)
            out["handshake"] = "OK"
            out["peer_info"].update({
                "user_agent": shake["user_agent"],
                "capabilities": shake["capabilities"],
                "total_difficulty": shake["total_difficulty"]})
            pong, rtt = p2p_exchange_ping(sock, params, args.timeout)
            out["pong"] = "PONG"
            out["peer_info"].update({"height": pong["height"],
                                     "height_delta": pong["height"] - params["height"],
                                     "rtt_ms": round(rtt * 1000, 1)})
            out["connection"] = "handshake completed, Pong received: fully responsive Grin node"
        except socket.timeout:
            if shake is None:
                out["handshake"] = "TIMEOUT"
                out["connection"] = "TCP accepted, Hand sent, but no answer within the timeout"
            else:
                out["pong"] = "NO_PONG"
                out["connection"] = "handshake completed, but no Pong within the timeout"
        except ProbeStop as exc:
            if shake is None:
                out["handshake"] = exc.tag
            else:
                out["pong"] = "NO_PONG" if exc.tag == "CLOSED_BY_PEER" else exc.tag
            out["connection"] = exc.human
        except (ValueError, OSError) as exc:
            out["handshake"] = out["handshake"] or "MALFORMED"
            out["connection"] = f"protocol error after connect ({exc})"
    finally:
        try:
            sock.close()
        except OSError:
            pass
    return out


###############################
## Peer survey: network-wide report (markdown table, geo, HTML map)
###############################
## Row classes and where each field comes from -- keep the evidence levels
## honest:
##   connected  : live session of OUR node; version/height from
##                get_connected_peers (authoritative, zero extra traffic)
##   online     : P2P probe reached the port; version from the handshake
##                Shake, height from the Pong (live, but a snapshot)
##   offline    : probe got refused / no answer
##   unknown    : in the peer DB, not probed (--probe budget exhausted);
##                user_agent/last_connected are DB memories of the LAST
##                contact and may be months stale


def _plain(text):
    """Text received from peers, reduced to printable characters."""
    return "".join(c if c.isprintable() else "?" for c in str(text))[:200]


def _md_escape(text):
    return (_plain(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace("|", "\\|"))


def _js(value):
    """JSON that is safe to place inside an HTML <script> element."""
    return json.dumps(value).replace("<", "\\u003c")


def _short_ua(ua):
    """'MW/Grin 5.2.1 [node]' -> '5.2.1' style short version string."""
    if not ua:
        return ""
    return _plain(ua).replace("MW/Grin", "").strip()


def ipapi_lookup(ip_addrs, timeout=10.0):
    """Batch-lookup country/city/lat/lon/isp for public peer IPs via ip-api.com.
    Returns {ip: geo_dict}. All failures degrade to {} entries silently --
    the table just omits those columns' values."""
    out = {}
    ips = list(dict.fromkeys(ip_addrs))  ## dedupe, keep order
    for i in range(0, len(ips), IPAPI_BATCH_SIZE):
        chunk = ips[i:i + IPAPI_BATCH_SIZE]
        body = json.dumps(chunk).encode()
        req = urllib.request.Request(IPAPI_BATCH_URL, data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                for entry in json.load(resp) or []:
                    ip = entry.get("query")
                    if entry.get("status") == "success" and ip:
                        out[ip] = entry
        except (urllib.error.URLError, OSError, json.JSONDecodeError):
            continue
    return out


MAP_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Grin peers</title>
<link rel="stylesheet" href="{maplibre_css}" integrity="{css_hash}" crossorigin="anonymous">
<script src="{maplibre_js}" integrity="{js_hash}" crossorigin="anonymous"></script>
<style>
 html, body {{ margin: 0; height: 100%; }}
 #map {{ height: 100vh; }}
 .pop {{ font-size: 12px; line-height: 1.5; }}
 .dot {{ width: 12px; height: 12px; border-radius: 50%;
         border: 2px solid #fff; box-shadow: 0 0 2px #000; }}
</style>
</head>
<body>
<div id="map"></div>
<script>
var peers = {peers_json};
var map = new maplibregl.Map({{
  container: 'map',
  style: {style_json},
  center: [0, 20],
  zoom: 1.5
}});
map.addControl(new maplibregl.NavigationControl());
function esc(s) {{
  return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {{
    return {{'&': '&amp;', '<': '&lt;', '>': '&gt;',
             '"': '&quot;', "'": '&#39;'}}[c];
  }});
}}
peers.forEach(function (p) {{
  if (p.lat === null || p.lon === null) return;
  var dot = document.createElement('div');
  dot.className = 'dot';
  dot.style.background = p.online ? '#2a9d34' : '#c0392b';
  var popup = new maplibregl.Popup({{offset: 14}}).setHTML(
    '<div class="pop"><b>' + esc(p.addr) + '</b><br>' + esc(p.status) +
    (p.ua ? '<br>version: ' + esc(p.ua) : '') +
    (p.height ? '<br>height: ' + esc(p.height) : '') +
    (p.country ? '<br>' + esc(p.country) : '') + '</div>');
  new maplibregl.Marker({{element: dot}}).setLngLat([p.lon, p.lat])
    .setPopup(popup).addTo(map);
}});
</script>
</body>
</html>
"""


def resolve_map_style(choice):
    """--map-style accepts a style NAME from MAP_STYLES or a full http(s) URL
    of any MapLibre style (e.g. a self-hosted OpenFreeMap instance)."""
    if choice in MAP_STYLES:
        return MAP_STYLES[choice]
    if choice.startswith("http://") or choice.startswith("https://"):
        return choice
    raise ValueError(f"unknown --map-style {choice!r}: use one of "
                     f"{', '.join(sorted(MAP_STYLES))} or a full style URL")


def _write_map(rows, path, style_url):
    """Write a self-contained MapLibre GL map (tiles and style fetched from
    the network when the file is opened). Green = live, red = offline. Peers
    without coords (unknown or --geo not used) are omitted from the map.
    Basemap: OpenFreeMap (openfreemap.org) -- free vector tiles, no API key,
    no registration, attribution added automatically by MapLibre."""
    peers = []
    for r in rows:
        if not r.get("lat") or not r.get("lon"):
            continue
        peers.append({"addr": r["address"], "lat": r["lat"], "lon": r["lon"],
                      "status": r["status"], "ua": r.get("version") or "",
                      "height": r.get("height") or "",
                      "country": r.get("country") or "",
                      "online": r["status"] in ("connected", "online")})
    doc = MAP_HTML_TEMPLATE.format(peers_json=_js(peers),
                                   style_json=_js(style_url),
                                   maplibre_js=MAPLIBRE_JS,
                                   maplibre_css=MAPLIBRE_CSS,
                                   js_hash=MAPLIBRE_JS_HASH,
                                   css_hash=MAPLIBRE_CSS_HASH)
    pathlib.Path(path).write_text(doc, encoding="utf-8")


def cmd_peerreport(args):
    """Survey all peers our node knows: connected (live), DB peers (memories),
    and up to --probe N recently-active DB peers (live P2P handshake)."""
    owner = _rpc("owner", args)
    params_base = peer_chain_params(args)
    our_height = params_base["height"]

    ## 1) Connected peers: authoritative, no probing.
    rows = []
    seen = set()
    conn = owner.call("get_connected_peers") or []
    for p in conn:
        addr = str(p.get("addr") or "")
        if not addr:
            continue
        seen.add(addr)
        rows.append({"address": addr, "status": "connected",
                     "version": _short_ua(p.get("user_agent")),
                     "height": p.get("height"),
                     "source": "live session",
                     "last_connected": None,
                     "flags": p.get("direction")})

    ## 2) Peer DB entries: memories of past contacts, capped by --limit,
    ##    newest last_connected first.
    db = owner.call("get_peers", [None]) or []
    db.sort(key=lambda e: int(e.get("last_connected") or 0), reverse=True)

    def ip_of(addr):
        host = addr.rpartition(":")[0]
        try:
            ipaddress.ip_address(host.strip("[]"))
            return host.strip("[]")
        except ValueError:
            return None

    candidates = []
    for entry in db:
        addr = str(entry.get("addr") or "")
        if not addr or addr in seen:
            continue
        candidates.append(entry)
    probe_set = {e.get("addr") for e in candidates[:args.probe]}

    for entry in candidates[:args.limit]:
        addr = str(entry.get("addr"))
        flags = entry.get("flags")
        banned = str(flags).lower() == "banned"
        row = {"address": addr,
               "version": _short_ua(entry.get("user_agent")),
               "height": None,
               "last_connected": iso_utc(entry.get("last_connected")),
               "flags": ("banned" if banned else ""),
               "source": "peer db"}
        if addr in probe_set:
            probe = p2p_probe(addr, args)
            if probe["tcp"] == "ACCEPTED":
                info = probe["peer_info"]
                row["status"] = "online"
                row["source"] = "p2p probe"
                if info.get("user_agent"):
                    row["version"] = _short_ua(info["user_agent"])
                if probe["pong"] == "PONG" and info.get("height"):
                    row["height"] = info["height"]
                    row["source"] = "p2p probe (pong)"
                elif probe["connection"]:
                    row["flags"] = "; ".join(
                        f for f in (row["flags"], probe["connection"]) if f)
            else:
                row["status"] = "offline"
                row["source"] = "p2p probe"
                row["flags"] = "; ".join(
                    f for f in (row["flags"], probe.get("connection")) if f)
        else:
            row["status"] = "unknown"
        rows.append(row)

    ## 3) Optional geography for the map.
    geo = {}
    if args.geo:
        ips = [ip_of(r["address"]) for r in rows]
        geo = ipapi_lookup([ip for ip in ips if ip])
        for r in rows:
            ip = ip_of(r["address"])
            g = geo.get(ip) or {}
            r["country"] = g.get("country")
            r["city"] = g.get("city")
            r["lat"] = g.get("lat")
            r["lon"] = g.get("lon")
    elif args.map:
        print("note: --map without --geo has no coordinates; "
              "no markers can be placed.", file=sys.stderr)

    ## 4) Output: markdown table.
    n_online = sum(1 for r in rows if r["status"] in ("connected", "online"))
    lines = []
    lines.append(f"# Grin peer report ({time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())})")
    lines.append("")
    lines.append(f"Our node: `{args.url}` at height {our_height}. "
                 f"{len(rows)} peers listed, {n_online} live.")
    lines.append("")
    lines.append("Evidence levels per row: `connected` = live session of our node "
                 "(authoritative); `online` = P2P probe answered (live snapshot); "
                 "`offline` = probe refused/no answer; `unknown` = peer-db memory "
                 "of last contact, not probed.")
    lines.append("")
    cols = ["Address", "Status", "Version", "Height", "Last connected",
            "Flags/Notes"]
    if args.geo:
        cols.insert(5, "Location")
    lines.append("| " + " | ".join(cols) + " |")
    lines.append("|" + "|".join(["---"] * len(cols)) + "|")
    for r in rows:
        height = r.get("height")
        if height is not None and our_height:
            height = f"{height} ({int(height) - our_height:+d})"
        cells = [f"`{_md_escape(r['address'])}`",
                 r["status"],
                 _md_escape(r.get("version") or ""),
                 _md_escape(height if height is not None else ""),
                 _md_escape(r.get("last_connected") or ""),
                 _md_escape("; ".join(
                     f for f in (r.get("flags") or "", r.get("source") or "") if f))]
        if args.geo:
            loc = ", ".join(str(x) for x in
                            (r.get("city"), r.get("country")) if x)
            cells.insert(5, _md_escape(loc))
        lines.append("| " + " | ".join(cells) + " |")
    report = "\n".join(lines) + "\n"
    print(report)

    if args.map:
        style_url = resolve_map_style(args.map_style)
        _write_map(rows, args.map, style_url)
        print(f"map written: {args.map}", file=sys.stderr)
    return 0


###############################
## CLI help texts (example + curl per command)
###############################
## Rendered as the epilog of each subcommand's --help, and printable with
## `python grin_wand.py help <command>`. The curl lines hit the same endpoint
## with the same method/params the CLI sends -- each curl is ONE line, so it
## survives copy-paste on Windows shells (backslash line continuations do not).
## Chain-data examples use REAL mainnet values from grin-rfc 0007.
## No curl example exists for `peer` or `info`: the first speaks the P2P
## protocol, the second only prints -- neither is an HTTP call.

IS_WINDOWS = os.name == "nt"


def _secret_path(api):
    """Absolute path of the secret file for a namespace, from the DYNAMICALLY
    discovered node directory (server.toml's directory, else ~/.grin/<chain>,
    which Path.home() resolves per OS) -- the same directory the tool itself
    reads at runtime, not a hardcoded '~/.grin/main'."""
    return pathlib.Path(DEFAULT_DIR) / SECRET_FILES[api]


def _secret_hint(api):
    """Shell expression that yields the secret file's content, for the
    platform this help is printed on: PowerShell's $(Get-Content ...) on
    Windows, $(cat ...) elsewhere. The path inside it is the discovered one."""
    path = _secret_path(api)
    if IS_WINDOWS:
        return f"$(Get-Content '{path}')"
    return f"$(cat '{path}')"


def _curl(api, method, params):
    """One-line curl: exactly what the CLI sends, pasted as a single command.

    Platform-aware. On Windows the binary must be curl.exe: PowerShell's own
    `curl` is an alias for Invoke-WebRequest, which has no -u option (hence
    the earlier 'parameter name u is ambiguous' error). The JSON body is
    PIPED into curl's stdin rather than passed as an argument, because
    PowerShell strips embedded double quotes when it hands arguments to a
    native program: --data '{"jsonrpc":"2.0"}' arrives at curl.exe as
    {jsonrpc:2.0} and the node answers 'Invalid request body: key must be a
    string'. Backslash-escaping the inner quotes fixes Windows PowerShell
    5.1 but breaks PowerShell 7.3+ (which passes arguments verbatim), so the
    stdin pipe -- version-independent -- is the safe route.
    Elsewhere: plain curl, $(cat ...), --data with the JSON body inline."""
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                      separators=(",", ":"))
    secret = _secret_hint(api)
    if IS_WINDOWS:
        return (f"'{body}' | curl.exe -u \"grin:{secret}\" "
                f"-H \"Content-Type: application/json\" -X POST "
                f"--data-binary '@-' {DEFAULT_URL}/v2/{api}")
    return (f"curl -u \"grin:{secret}\" -H 'Content-Type: application/json' "
            f"-X POST --data '{body}' {DEFAULT_URL}/v2/{api}")


HELP_STATUS = f"""\
node status: chain, protocol version, connections, sync state (owner API).

example:
  python grin_wand.py status

curl (one line):
{_curl('owner', 'get_status', [])}
"""

HELP_TIP = f"""\
shows the current chain tip (height, head hash, total difficulty).

example:
  python grin_wand.py tip

curl (one line):
{_curl('foreign', 'get_tip', [])}
"""

HELP_VERSION = f"""\
shows the node version and block header version.

example:
  python grin_wand.py version

curl (one line):
{_curl('foreign', 'get_version', [])}
"""

HELP_BLOCK = f"""\
fetches one block by height or 64-char hash. --raw prints the full JSON.

example (real mainnet block from grin-rfc 0007, height 374274):
  python grin_wand.py block {EXAMPLE_BLOCK_HEIGHT}
  python grin_wand.py block {EXAMPLE_BLOCK_HASH}

curl (one line):
{_curl('foreign', 'get_block', [EXAMPLE_BLOCK_HEIGHT, None, None])}
"""

HELP_BLOCKS = f"""\
fetches blocks in a height range, capped by --max.

example:
  python grin_wand.py blocks {EXAMPLE_BLOCK_HEIGHT} {EXAMPLE_OUTPUT_RANGE[0]} --max 2

curl (one line):
{_curl('foreign', 'get_blocks', [EXAMPLE_BLOCK_HEIGHT, EXAMPLE_OUTPUT_RANGE[0], 2, False])}
"""

HELP_HEADER = f"""\
fetches one block header by height or hash (smaller answer than block).

example (real mainnet header hash, block 374336, from grin-rfc 0007):
  python grin_wand.py header {EXAMPLE_HEADER_HASH}

curl (one line):
{_curl('foreign', 'get_header', [None, EXAMPLE_HEADER_HASH, None])}
"""

HELP_KERNEL = f"""\
locates a kernel by its 66-char excess commitment.

example (a real mainnet coinbase kernel, included at height 374557,
from grin-rfc 0007):
  python grin_wand.py kernel {EXAMPLE_KERNEL_EXCESS}

curl (one line):
{_curl('foreign', 'get_kernel', [EXAMPLE_KERNEL_EXCESS, None, None])}
"""

HELP_OUTPUTS = f"""\
lists outputs created in a height range.

example (real mainnet heights containing the commits 09bab2bd.../08ecd94a...,
from grin-rfc 0007):
  python grin_wand.py outputs {EXAMPLE_OUTPUT_RANGE[0]} {EXAMPLE_OUTPUT_RANGE[1]}

curl (one line):
{_curl('foreign', 'get_outputs', [None, EXAMPLE_OUTPUT_RANGE[0], EXAMPLE_OUTPUT_RANGE[1], False, False])}
"""

HELP_PMMR = f"""\
PMMR indices for a block height range (maps heights to output/kernel MMR positions).

example:
  python grin_wand.py pmmr {EXAMPLE_BLOCK_HEIGHT} {EXAMPLE_OUTPUT_RANGE[0]}

curl (one line):
{_curl('foreign', 'get_pmmr_indices', [EXAMPLE_BLOCK_HEIGHT, EXAMPLE_OUTPUT_RANGE[0]])}
"""

HELP_UTXO = f"""\
walks the whole unspent output set via PMMR paging. --sum adds the
total supply, calculated from the height: output amounts are hidden in Grin.
(a full mainnet walk takes a while; that is expected).

example:
  python grin_wand.py utxo --sum --page 1000

curl (one line):
{_curl('foreign', 'get_unspent_outputs', [0, None, 1000, False])}
"""

HELP_MEMPOOL = f"""\
pool sizes (txpool, stempool) plus the unconfirmed transactions.

example:
  python grin_wand.py mempool

curl (one line each):
{_curl('foreign', 'get_pool_size', [])}
{_curl('foreign', 'get_stempool_size', [])}
{_curl('foreign', 'get_unconfirmed_transactions', [])}
"""

HELP_PUSH_TX = f"""\
broadcasts a transaction read from a JSON file. Default follows Dandelion
(stem phase); --fluff broadcasts directly.

example:
  python grin_wand.py push-tx tx.json

curl (one line; tx object abbreviated here -- send the full one):
{_curl('foreign', 'push_transaction', [{'<full tx object>': 'see file'}, False])}
"""

HELP_DIFFICULTY = f"""\
shows the network difficulty: the accumulated total difficulty at the tip,
plus the per-block difficulty of the last --blocks headers with the trend
(rising / steady / falling). A block's own difficulty is derived from the
API data as the change in total_difficulty it caused (TD(h) - TD(h-1)) --
the header has no per-block difficulty field, only total_difficulty,
edge_bits and secondary_scaling. edge_bits is printed for reference.
Grin recalculates difficulty every block, so single values wiggle -- the
average and the trend are the informative part. Each block shown costs one
header call, so keep --blocks reasonable.

--graph adds a one-line sparkline of the same per-block values, oldest on
the left: one Unicode block character per block, scaled between the
lowest and highest value in the series. Plain text (no terminal escapes),
so it pastes into a chat, a log or a README. Low/high values are printed
under it so the glyph scale is never a guess.

example:
  python grin_wand.py difficulty
  python grin_wand.py difficulty --blocks 120
  python grin_wand.py difficulty --blocks 60 --graph

curl (one line each):
{_curl('foreign', 'get_tip', [])}
{_curl('foreign', 'get_header', [4172847, None, None])}
"""

HELP_PEERS = f"""\
lists peers currently connected to this node plus the peer database (owner API).

example:
  python grin_wand.py peers

curl (one line each):
{_curl('owner', 'get_connected_peers', [])}
{_curl('owner', 'get_peers', [None])}
"""

HELP_PEER = """\
checks whether a single Grin peer is online. Combines the node's own view
(current session, peer database) with a live P2P probe: TCP connect, then the
binary Grin handshake (Hand -> Shake -> Ping -> Pong). Port defaults to 3414
(mainnet). Verdict ONLINE means the peer answered on its P2P port; the
handshake/Pong lines say how healthy it is. There is deliberately no curl
example: this is not an HTTP call.

example:
  python grin_wand.py peer 70.50.33.130:3414
  python grin_wand.py peer 70.50.33.130:3414 --no-probe
"""

HELP_PEERREPORT = f"""\
network-wide peer report as a markdown table: address, online status, node
version, height, last-contact time, plus optional geolocation. Connected
peers come from get_connected_peers (authoritative); database peers are
listed from stored data (user_agent/last_connected are memories of the last
contact); only the --probe N most recently active db peers get a live P2P
handshake (raising --probe sends more handshakes and risks peer bans).
--geo resolves country/city/coords via ip-api.com (peer IPs are sent to that
third party: opt-in for a reason). --map FILE writes a self-contained HTML
map (MapLibre GL + OpenFreeMap tiles; open it in a browser; needs --geo for
markers). Basemap: OpenFreeMap -- free vector tiles, no API key, no signup,
no cookies (openfreemap.org); attribution is added automatically.
--map-style picks a style name ({', '.join(sorted(MAP_STYLES))}) or a full
MapLibre style URL. Why not the usual suspects: OpenStreetMap's own tile
servers refuse pages opened from disk (file:// sends no Referer: 'App access
blocked'), and CARTO's raster basemaps now require an API key ('API key
required' watermark). Saves nicely to a file with shell redirection.

example:
  python grin_wand.py peerreport --probe 10
  python grin_wand.py peerreport --probe 20 --geo --map peers.html --limit 100
  python grin_wand.py peerreport --geo --map peers.html --map-style dark

curl (one line each; the underlying owner-API reads):
{_curl('owner', 'get_connected_peers', [])}
{_curl('owner', 'get_peers', [None])}
"""

HELP_VALIDATE = f"""\
validates chain state from the local DB; long-running on a full node (owner API).
--assume-valid skips range proof/kernel signature verification.

example:
  python grin_wand.py validate --assume-valid

curl (one line):
{_curl('owner', 'validate_chain', [True])}
"""

HELP_COMPACT = f"""\
compacts the chain (prunes historical block bodies). Owner API.

example:
  python grin_wand.py compact

curl (one line):
{_curl('owner', 'compact_chain', [])}
"""

HELP_BAN = f"""\
bans a peer address in this node's peer database. Owner API.

example:
  python grin_wand.py ban 70.50.33.130:3414

curl (one line):
{_curl('owner', 'ban_peer', ['70.50.33.130:3414'])}
"""

HELP_UNBAN = f"""\
lifts a ban for a peer address. Owner API.

example:
  python grin_wand.py unban 70.50.33.130:3414

curl (one line):
{_curl('owner', 'unban_peer', ['70.50.33.130:3414'])}
"""

HELP_RAW = f"""\
sends any JSON-RPC method with a JSON params array, straight through.
Use --api owner for owner-side methods.

example:
  python grin_wand.py raw get_kernel '["{EXAMPLE_KERNEL_EXCESS}", null, null]'
  python grin_wand.py raw get_connected_peers --api owner

curl (one line; substitute your method/params):
{_curl('foreign', 'get_kernel', [EXAMPLE_KERNEL_EXCESS, None, None])}
"""

HELP_PRICE = """\
shows the current grin price in BTC and USD, including the 24-hour change
in percent. Reads CoinGecko's public simple/price endpoint: no node, no API
key, no third-party library -- one plain HTTPS GET. Free-tier rate limits
apply, so don't poll this in a loop. Small prices are printed in plain
decimal form (0.000000244745), never scientific notation.

example:
  python grin_wand.py price

curl (one line):
  curl 'https://api.coingecko.com/api/v3/simple/price?ids=grin&vs_currencies=btc,usd&include_24hr_change=true'
"""

HELP_SUMMARY = f"""\
shows curated network stats from world.grin.money's public summary endpoint:
tip height, hashrate (GPS), difficulty, total kernels/outputs, mempool size
and UTXO count. No node needed; one plain HTTPS GET. The site's own 'updated'
timestamp is omitted on purpose: you know when you ran the command.

If a local node is reachable, the output also compares its tip height with
the network tip -- an instant sync-lag check. That line is skipped silently
when no node answers. If the site ever changes its response schema, the
command falls back to a generic dump of the raw JSON instead of guessing.

example:
  python grin_wand.py summary

curl (one line):
  curl '{SUMMARY_URL}'
"""

HELP_REORG = f"""\
watches the chain tip for reorgs, using a small state file. Two modes:

LIVE MONITOR (runs until killed):
  python grin_wand.py reorg --watch
  python grin_wand.py reorg --watch 30       # poll every 30 s instead of 60 s

  Repolls the tip at the given interval and repaints the whole terminal on
  every poll: connection header, tip status of the latest cycle, a CHAIN
  RIBBON that grows one glyph per new block (1 = block on the main chain,
  2/3/... = orphaned side chains drawn at the heights where they lived),
  the event list, one digit fork diagram per event (each glyph is one block,
  joined at the fork point '^') and a bar chart of all depths on record
  (one '#' per replaced block, newest first, depth number always printed so
  a capped bar cannot misrepresent magnitude). The screen refreshes the
  moment new data arrives (or the node drops -- an error line is shown and
  polling continues). Stop with Ctrl+C.

ONE-SHOT MODE (cron-friendly; one cycle, then exit):
  python grin_wand.py reorg
  python grin_wand.py reorg --file grin_reorgs.json --show 10
  python grin_wand.py reorg --reset          # forget history, start fresh
  python grin_wand.py reorg --no-graph       # numbers only, no ASCII graph

Detection (both modes): fetch the tip; if it builds directly on the last
stored head, all is well; if the height merely jumped ahead (offline between
polls), the stored height's header is checked -- same hash = no reorg, just
missed blocks; if the stored head is really gone from the chain (reorg!),
headers are walked back until a stored tip hash reappears -- that is the fork
point, and (stored height - fork height) is the reorg depth. Events persist
in the state file and survive restarts.

Limits: only reorgs that changed the tip between two polls are visible
(two reorgs inside one interval collapse to the final state); the walk-back
searches at most 1440 blocks (a day); header fetches happen only when a
reorg is suspected. Set a smaller --interval on your cron, not here: this
command runs once per invocation in one-shot mode.

curl (one line each; the underlying reads):
{_curl('foreign', 'get_tip', [])}
{_curl('foreign', 'get_header', ['<height>', None, None])}
"""

HELP_INFO = """\
prints ASCII art of the Grin cat with the project motto and links.
Purely decorative; needs no node and no connection. No curl example
exists: this is not an HTTP call.

example:
  python grin_wand.py info
"""

HELP_HELP = """\
prints the grouped command overview (the three sections: GRIN NODE OWNER
API, GRIN NODE FOREIGN API, EXTRA FUNCTIONALITY) -- or, when a command name
is given, the full manual page of that command, identical to
'<command> --help'.

example:
  python grin_wand.py help
  python grin_wand.py help difficulty
"""


###############################
## CLI commands (node API)
###############################
## Namespace policy matches the previous version: owner-API commands construct
## their own GrinRPC("owner", ...) implicitly. No --api flag except on `raw`.


LONG_CALL_TIMEOUT = 6 * 3600   ## validate/compact can run for a long time


def _rpc(api, args, timeout=60.0):
    return GrinRPC(api, args.url, args.node_dir, timeout)


def cmd_status(args):
    st = _rpc("owner", args).call("get_status") or {}
    tip = st.get("tip") or {}
    print(f"chain            : {st.get('chain')}")
    print(f"node             : {st.get('user_agent')} (protocol {st.get('protocol_version')})")
    print(f"connections      : {st.get('connections')}")
    print(f"sync_status      : {st.get('sync_status')}")
    print(f"sync_info        : {st.get('sync_info')}")
    print(f"tip height       : {tip.get('height')}")
    print(f"tip hash         : {tip.get('last_block_pushed')}")
    print(f"previous block   : {tip.get('prev_block_to_last')}")
    print(f"total difficulty : {tip.get('total_difficulty')}")


def cmd_tip(args):
    print(json.dumps(_rpc("foreign", args).call("get_tip"), indent=2, sort_keys=True))


def cmd_version(args):
    v = _rpc("foreign", args).call("get_version") or {}
    print(f"node_version        : {v.get('node_version')}")
    print(f"block_header_version: {v.get('block_header_version')}")


def cmd_block(args):
    foreign = _rpc("foreign", args)
    block = foreign.call("get_block", block_ref_to_params(args.ref))
    if args.raw:
        print(json.dumps(block, indent=2, sort_keys=True))
        return
    header = block.get("header") or {}
    td = header.get("total_difficulty")
    try:
        diff = block_difficulty(foreign, header.get("height"),
                                int(td) if td is not None else None)
    except (TypeError, ValueError, GrinError):
        diff = None
    print(f"height           : {header.get('height')}")
    print(f"hash             : {header.get('hash')}")
    print(f"timestamp        : {header.get('timestamp')}")
    print(f"previous         : {header.get('previous')}")
    print(f"difficulty       : {diff if diff is not None else 'n/a'}"
          "  (per-block: total_difficulty delta vs previous block)")
    print(f"total_difficulty : {header.get('total_difficulty')}")
    print(f"edge_bits        : {header.get('edge_bits')}")
    print(f"inputs/outputs/kernels : "
          f"{len(block.get('inputs') or [])}/{len(block.get('outputs') or [])}/{len(block.get('kernels') or [])}")


def cmd_header(args):
    h = _rpc("foreign", args).call("get_header", block_ref_to_params(args.ref)) or {}
    print(f"height           : {h.get('height')}")
    print(f"hash             : {h.get('hash')}")
    print(f"timestamp        : {h.get('timestamp')}")
    print(f"previous         : {h.get('previous')}")
    print(f"total_difficulty : {h.get('total_difficulty')}")
    print(f"edge_bits        : {h.get('edge_bits')}")
    print(f"version          : {h.get('version')}")


def cmd_blocks(args):
    listing = _rpc("foreign", args).call("get_blocks",
                                         [args.start, args.end, args.max, args.proof])
    blocks = listing.get("blocks", []) if isinstance(listing, dict) else listing
    for b in blocks:
        h = b.get("header") or b
        print(f"{h.get('height')}\t{h.get('timestamp')}\t{h.get('previous')}")
    last = listing.get("last_retrieved_height") if isinstance(listing, dict) else "n/a"
    print(f"-- {len(blocks)} block(s); last_retrieved_height: {last}")


def cmd_kernel(args):
    loc = _rpc("foreign", args).call("get_kernel", [args.excess, None, None]) or {}
    tk = loc.get("tx_kernel") or {}
    print(f"height      : {loc.get('height')}")
    print(f"mmr_index   : {loc.get('mmr_index')}")
    ## features is "Coinbase" or {"Plain": {"fee": ...}},
    ## {"HeightLocked": {"fee": ..., "lock_height": ...}} and so on.
    features = tk.get("features")
    details = {}
    if isinstance(features, dict) and features:
        features, details = next(iter(features.items()))
        details = details if isinstance(details, dict) else {}
    print(f"features    : {features}")
    for key, value in details.items():
        print(f"{key:<12}: {value}" + (" nanogrin" if key == "fee" else ""))
    print(f"excess      : {tk.get('excess')}")
    print(f"excess_sig  : {tk.get('excess_sig')}")


def cmd_outputs(args):
    outs = _rpc("foreign", args).call(
        "get_outputs", [None, args.start, args.end, args.proof, args.merkle]) or []
    for o in outs:
        print(f"{o.get('block_height')}\t{o.get('mmr_index')}\t"
              f"{o.get('output_type')}\t{o.get('commit')}")
    print(f"-- {len(outs)} output(s)")


def cmd_pmmr(args):
    res = _rpc("foreign", args).call("get_pmmr_indices", [args.start, args.end]) or {}
    print(f"highest_index        : {res.get('highest_index')}")
    print(f"last_retrieved_index : {res.get('last_retrieved_index')}")


def cmd_utxo(args):
    count = 0
    for o in iter_unspent_outputs(_rpc("foreign", args),
                                  page=args.page, include_proof=args.proof):
        count += 1
        if count <= 5 or args.limit:
            print(f"{o.get('block_height')}\t{o.get('mmr_index')}\t"
                  f"{o.get('output_type')}\t{o.get('commit')}")
        if count % 10000 == 0:
            print(f"  ... {count} outputs scanned", file=sys.stderr)
        if args.limit and count >= args.limit:
            break
    print(f"-- outputs: {count}")
    if args.sum:
        ## Output amounts are hidden in commitments, so they cannot be added
        ## up. The supply follows from the height: 60 grin per block,
        ## genesis included.
        tip = _rpc("foreign", args).call("get_tip") or {}
        height = int(tip.get("height") or 0)
        print(f"-- supply at height {height}: {(height + 1) * 60:,} GRIN "
              "(60 per block; output amounts are hidden)")


def cmd_mempool(args):
    rpc = _rpc("foreign", args)
    print(f"txpool size   : {rpc.call('get_pool_size')}")
    print(f"stempool size : {rpc.call('get_stempool_size')}")
    txs = rpc.call("get_unconfirmed_transactions") or []
    print(f"unconfirmed   : {len(txs)}")
    for t in txs[:5]:
        print("  " + json.dumps(t, sort_keys=True)[:200])


def cmd_push_tx(args):
    with open(args.file) as fh:
        tx = json.load(fh)
    _rpc("foreign", args).call("push_transaction", [tx, args.fluff])
    print(f"pushed (fluff={args.fluff})")


def cmd_difficulty(args):
    """Network difficulty: total accumulated difficulty at the tip plus the
    per-block difficulty of recent headers. The node API header carries only
    the cumulative total_difficulty (no per-block difficulty field), so a
    block's own difficulty is derived as TD(h) - TD(h-1) -- the amount it
    added to the running total. Educational note: Grin recalculates
    difficulty every block (a dampened moving-average design), so
    single-block values wiggle -- the average and the trend are the signal,
    not any one number. With --graph a one-line sparkline of the same values
    is drawn, oldest on the left, with the low/high numbers under it."""
    foreign = _rpc("foreign", args)
    tip = foreign.call("get_tip") or {}
    height = int(tip.get("height") or 0)
    total = int(tip.get("total_difficulty") or 0)
    print(f"tip height       : {height}")
    print(f"total difficulty : {total:,}  (accumulated over the whole chain)")
    if height <= 0:
        return

    ## Fetch one extra header below the requested window: it is the
    ## predecessor needed for the oldest block's total_difficulty delta.
    n = max(1, min(args.blocks, height))
    lowest = max(0, height - n)
    headers = {}
    for h in range(height, lowest - 1, -1):
        hdr = foreign.call("get_header", [h, None, None]) or {}
        if not hdr.get("hash"):
            break
        headers[h] = hdr
    if not headers:
        print("no headers returned for the requested height range")
        return

    rows = []
    for h in range(height, lowest, -1):
        hdr = headers.get(h)
        if hdr is None:
            break
        td = hdr.get("total_difficulty")
        prev = headers.get(h - 1)
        diff = None
        if td is not None:
            if h == 0:
                diff = int(td)
            elif prev is not None and prev.get("total_difficulty") is not None:
                diff = int(td) - int(prev["total_difficulty"])
        rows.append((h, diff, hdr.get("edge_bits")))
    if not rows:
        return

    for h, diff, bits in rows:
        d_s = f"{diff:>14,}" if diff is not None else f"{'n/a':>14}"
        print(f"  block {h:<9} difficulty {d_s}  edge_bits {bits}")
    vals = [diff for _, diff, _ in rows if diff]
    if not vals:
        print(f"-- cannot compute per-block difficulty: the node returned no "
              f"total_difficulty values for blocks {lowest}..{height} "
              "(still syncing?)")
        return
    avg = sum(vals) / len(vals)
    half = max(1, len(vals) // 2)
    newer = sum(vals[:half]) / half
    older = sum(vals[half:]) / max(1, len(vals) - half) if len(vals) > half else newer
    if newer > older * 1.01:
        trend = "rising"
    elif newer < older * 0.99:
        trend = "falling"
    else:
        trend = "steady"
    print(f"-- last {len(vals)} block(s): avg {avg:,.0f}, "
          f"min {min(vals):,}, max {max(vals):,} -- trend: {trend}")

    if args.graph:
        ## rows are newest-first; reverse so the graph reads left-to-right
        ## oldest -> newest, matching the chain's own direction.
        series = [d for _, d, _ in reversed(rows) if d is not None]
        if series:
            print()
            print(f"  difficulty sparkline (blocks {lowest}..{height}, "
                  "oldest -> newest):")
            print("  " + sparkline(series))
            print(f"  low {min(series):,}   high {max(series):,}")
            print("  legend: lowest block is the first glyph, highest the "
                  f"last ({SPARK_LEVELS[0]} .. {SPARK_LEVELS[-1]})")


def cmd_peers(args):
    owner = _rpc("owner", args)
    conn = owner.call("get_connected_peers") or []
    print(f"connected ({len(conn)}):")
    for p in conn:
        print(f"  {str(p.get('addr')):<22} {str(p.get('direction')):<9} "
              f"height={p.get('height')} {_plain(p.get('user_agent'))}")
    peers = owner.call("get_peers", [None]) or []
    print(f"known ({len(peers)}):")
    for p in peers:
        print(f"  {str(p.get('addr')):<22} flags={p.get('flags')} "
              f"last_connected={p.get('last_connected')} {_plain(p.get('user_agent'))}")


def cmd_validate(args):
    owner = _rpc("owner", args, LONG_CALL_TIMEOUT)
    owner.call("validate_chain", [args.assume_valid])
    print(f"validate_chain: ok (assume_valid={args.assume_valid})")


def cmd_compact(args):
    _rpc("owner", args, LONG_CALL_TIMEOUT).call("compact_chain")
    print("compact_chain: ok")


def cmd_ban(args):
    _rpc("owner", args).call("ban_peer", [args.addr])
    print(f"banned {args.addr}")


def cmd_unban(args):
    _rpc("owner", args).call("unban_peer", [args.addr])
    print(f"unbanned {args.addr}")


def cmd_raw(args):
    params = json.loads(args.params)
    if not isinstance(params, list):
        raise SystemExit("params must be a JSON array, e.g. '[\"09c8...\", null, null]'")
    print(json.dumps(_rpc(args.api, args).call(args.method, params),
                     indent=2, sort_keys=True))


###############################
## CLI command: peer check (single peer)
###############################

def cmd_peer(args):
    """Is one specific peer online? Three signals, as in the previous version,
    plus the live P2P handshake when the TCP connect succeeds:
      1. get_connected_peers -> one of OUR current sessions (strongest)
      2. get_peers [addr]    -> what our node's peer db remembers
      3. P2P probe           -> the peer answers on its P2P port right now"""
    host, port = split_host_port(args.addr, P2P_PORT[args.network])
    args.addr = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    owner = _rpc("owner", args)
    r = {"addr": args.addr, "connected": False, "known": None}

    try:
        for p in owner.call("get_connected_peers") or []:
            if p.get("addr") == args.addr:
                r["connected"] = True
                r["known"] = p
                break
        if r["known"] is None:
            try:
                known = owner.call("get_peers", [args.addr]) or []
            except GrinError:
                known = []
            if known:
                r["known"] = known[0]
    except GrinError as exc:
        print(f"note: node view unavailable ({exc})", file=sys.stderr)

    print(f"peer            : {r['addr']}")
    state = "connected" if r["connected"] else "not connected"
    print(f"our session     : {state}")
    known = r["known"]
    if known:
        print(f"known peer      : flags={known.get('flags')} "
              f"last_connected={known.get('last_connected')} "
              f"last_banned={known.get('last_banned')} "
              f"ban_reason={known.get('ban_reason')} "
              f"{_plain(known.get('user_agent'))}")
    else:
        print("known peer      : not in this node's peer database")

    ## Live probe: ONLINE semantics as agreed = the port answered (TCP accepted).
    ## The handshake and Pong lines below characterise responsiveness.
    if args.no_probe:
        print("tcp probe       : skipped (--no-probe)")
        print("verdict         : " + ("ONLINE" if r["connected"]
                                      else "NOT CONNECTED (not probed)"))
        return 0 if r["connected"] else 1
    probe = p2p_probe(args.addr, args)
    online = r["connected"] or probe.get("tcp") == "ACCEPTED"
    print(f"tcp probe       : {probe.get('tcp') or 'n/a'}"
          + ("  <-- PEER IS ONLINE" if online else "  <-- PEER OFFLINE"))
    print(f"handshake       : {probe.get('handshake') or 'not attempted'}")
    if probe.get("connection"):
        print(f"detail          : {probe['connection']}")
    info = probe.get("peer_info") or {}
    if "user_agent" in info:
        print(f"peer says       : user_agent={info['user_agent']!r} "
              f"caps=0x{info['capabilities']:x}")
    if "height" in info:
        print(f"peer height     : {info['height']}  ({info['height_delta']:+d} vs our tip)")
        print(f"peer difficulty : {info['total_difficulty']}")
        print(f"round trip      : {info['rtt_ms']} ms")
    verdict = "ONLINE" if online else "OFFLINE/UNREACHABLE"
    print(f"verdict         : {verdict}")
    return 0 if online else 1


###############################
## CLI command: price (CoinGecko)
###############################

def _fmt_price(price):
    """Plain decimal form, never scientific notation:
      2.44745e-07 -> '0.000000244745'   (fixed point, trailing zeros cut)
      1.23        -> '1.2300'           (4 decimals, thousands separated)"""
    if price >= 1:
        return f"{price:,.4f}"
    s = f"{price:.12f}".rstrip("0")
    return s if s.endswith(".") is False and s != "0." else s + "0"


def cmd_price(args):
    """Current grin price in BTC and USD via CoinGecko's public endpoint.
    Deliberately stdlib-only: the pycoingecko package is a thin wrapper
    around this very GET, and pulling in a pip dependency for one request
    would undermine the zero-install property of this tool."""
    req = urllib.request.Request(COINGECKO_PRICE_URL,
                                 headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise GrinError("CoinGecko rate limit hit (HTTP 429): slow down "
                            "and retry later") from None
        raise GrinError(f"CoinGecko HTTP {exc.code} {exc.reason}") from None
    except urllib.error.URLError as exc:
        raise GrinError(f"cannot reach api.coingecko.com: {exc.reason}") from None

    grin = (data or {}).get("grin")
    if not grin:
        raise GrinError(f"no 'grin' entry in CoinGecko answer "
                        f"(coin delisted or id changed?): {data}")
    print(f"grin price (CoinGecko, {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}):")
    for cur in ("btc", "usd"):
        price = grin.get(cur)
        if price is None:
            print(f"  {cur:<5}: no data")
            continue
        change = grin.get(f"{cur}_24h_change")
        if change is None:
            tail = ""
        else:
            sign = "+" if change >= 0 else ""
            tail = f"  (24h {sign}{change:.1f}%)"
        print(f"  {cur:<5}: {_fmt_price(price)}{tail}")


###############################
## CLI command: summary (world.grin.money)
###############################

def _print_summary_tree(obj, indent=0):
    """Generic, schema-agnostic fallback renderer used only when the endpoint
    no longer matches the expected schema."""
    pad = "  " * indent
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                print(f"{pad}{k}:")
                _print_summary_tree(v, indent + 1)
            else:
                print(f"{pad}{str(k):<28} {v}")
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)):
                print(f"{pad}-")
                _print_summary_tree(item, indent + 1)
            else:
                print(f"{pad}- {item}")
    else:
        print(f"{pad}{obj}")


def cmd_summary(args):
    """Curated network summary from world.grin.money. Sends a distinct
    User-Agent: some public endpoints 403 the bare 'Python-urllib' one."""
    req = urllib.request.Request(
        SUMMARY_URL, headers={"Accept": "application/json",
                              "User-Agent": "grin_wand.py (Grin node CLI)"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(errors="replace")[:200]
        raise GrinError(f"HTTP {exc.code} {exc.reason} from {SUMMARY_URL}: {body}") from None
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
        raise GrinError(f"cannot fetch {SUMMARY_URL}: {exc}") from None

    if not isinstance(data, dict) or "tip_height" not in data:
        print("note: unexpected summary schema; showing the raw JSON",
              file=sys.stderr)
        _print_summary_tree(data)
        return 0

    def val(key, conv):
        ## Numbers may arrive as ints, floats or strings; tolerate all three.
        try:
            return conv(data[key])
        except (KeyError, TypeError, ValueError):
            return None

    height = val("tip_height", int)
    hashrate = val("current_hashrate", float)
    difficulty = val("current_difficulty", float)
    kernels = val("current_kernels", int)
    outputs = val("current_outputs", int)
    mempool = val("current_mempool", int)
    utxo = val("current_utxo", int)

    print(f"grin network summary (world.grin.money, "
          f"{time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}):")
    if height is not None:
        print(f"  tip height    : {height}")
    if hashrate is not None:
        print(f"  hashrate      : {hashrate:.2f} GPS")
    if difficulty is not None:
        print(f"  difficulty    : {difficulty:,.0f}")
    if kernels is not None:
        print(f"  kernels       : {kernels:,}")
    if outputs is not None:
        print(f"  outputs       : {outputs:,}")
    if mempool is not None:
        print(f"  mempool txs   : {mempool}")
    if utxo is not None:
        print(f"  utxo set      : {utxo:,}")

    ## Bonus: sync-lag check against the local node. Silent on any failure --
    ## this command must work with no node around.
    if height is not None:
        try:
            tip = _rpc("foreign", args).call("get_tip") or {}
            ours = int(tip.get("height") or 0)
            if ours:
                print(f"  our node tip  : {ours} ({ours - height:+d} vs network)")
        except GrinError:
            pass
    return 0


###############################
## CLI command: reorg monitor
###############################
## No node RPC exposes reorgs, but they are observable from outside: a tip
## that stops building on the previously observed head, with the old head
## hash missing from the chain, is a reorg. The state file records observed
## tips (bounded), detected events, and a chain ribbon: one glyph per block
## height over a sliding window. Every cycle extends the ribbon with the new
## main-chain blocks ('1'), so the live monitor's drawing grows with the
## chain even when nothing dramatic happens; a detected reorg draws the
## replaced heights in a row of their own with a side-chain glyph ('2',
## '3', ...), while the main row follows the new chain. Two run modes share
## one detection cycle: --watch loops live until Ctrl+C and repaints the
## terminal dashboard after every poll; without --watch the command runs one
## cycle and exits (cron-friendly). Graph rendering borrows termgraph's
## character-bar technique without the dependency.


def _load_reorg_state(path, reset):
    """Load tips/events/ribbon from the state file, tolerating corruption and
    older formats (which lack the ribbon -- defaults fill it in).
    Returns the mutable state dict."""
    state = {"tips": [], "events": [], "ribbon": [], "sides": [],
             "next_branch": 2}
    if path.is_file() and not reset:
        try:
            loaded = json.loads(path.read_text())
            if isinstance(loaded, dict):
                state.update(loaded)
        except json.JSONDecodeError:
            print(f"warning: unreadable state file {path}; starting fresh",
                  file=sys.stderr)
    state["tips"] = [t for t in (state.get("tips") or []) if t.get("hash")]
    state["events"] = list(state.get("events") or [])
    state["ribbon"] = [e for e in (state.get("ribbon") or [])
                       if isinstance(e, dict) and "height" in e]
    state["sides"] = [e for e in (state.get("sides") or [])
                      if isinstance(e, dict) and {"mark", "start", "end"} <= set(e)]
    state.setdefault("next_branch", 2)
    return state


def _save_reorg_state(path, state):
    try:
        path.write_text(json.dumps(state, indent=1))
    except OSError as exc:
        print(f"warning: could not write state file {path}: {exc}", file=sys.stderr)


def _ribbon_extend(state, start, end, mark):
    """Record heights start..end (inclusive) with a glyph in the ribbon.
    '1' = main chain, other marks = orphaned side chains. Heights are
    contiguous because every cycle fills every height it can account for;
    older entries are trimmed once the buffer exceeds REORG_RIBBON_KEEP."""
    rb = state["ribbon"]
    marks = {int(e["height"]): e["mark"] for e in rb}
    for h in range(max(0, start), end + 1):
        marks[h] = mark
    kept = sorted(marks)[-REORG_RIBBON_KEEP:]
    rb[:] = [{"height": h, "mark": marks[h]} for h in kept]


def _reorg_cycle(args, foreign, state):
    """ONE detection cycle. Mutates state (tips/events/ribbon) in place and
    returns the human-readable status lines for this cycle (nothing printed
    here, so both one-shot and live modes can render as they please)."""
    tip = foreign.call("get_tip") or {}
    height = int(tip.get("height") or 0)
    head = str(tip.get("last_block_pushed") or "")
    prev = str(tip.get("prev_block_to_last") or "")
    now = int(time.time())
    if not head:
        raise GrinError("get_tip returned no head hash")

    lines = []
    tips = state["tips"]
    events = state["events"]

    def add_tip():
        tips.append({"ts": now, "height": height, "hash": head})
        del tips[:-REORG_KEEP_TIPS]

    if not tips:
        add_tip()
        _ribbon_extend(state, height, height, "1")
        lines.append(f"baseline stored: height {height} head {head[:16]}...")
        return lines

    last = tips[-1]
    h0, x0 = int(last["height"]), str(last["hash"]).lower()
    if head.lower() == x0:
        lines.append(f"no change: height {height}, head {head[:16]}...")
    elif h0 <= height and prev.lower() == x0:
        add_tip()
        _ribbon_extend(state, h0 + 1, height, "1")
        lines.append(f"advanced: height {height} (+{height - h0}), "
                     f"builds on the last observed head")
    else:
        ## Suspicious: either the stored head is gone (reorg) or we just
        ## skipped blocks between polls. Disambiguate via the header at
        ## the stored height -- but only if our stored height still
        ## exists on the chain.
        stored_by_height = {int(t["height"]): str(t["hash"]).lower() for t in tips}
        reorg = h0 > height      ## height went backwards: definite reorg
        if not reorg:
            hdr = foreign.call("get_header", [h0, None, None]) or {}
            if str(hdr.get("hash") or "").lower() != x0:
                reorg = True
        if not reorg:
            add_tip()
            _ribbon_extend(state, h0 + 1, height, "1")
            lines.append(f"advanced: height {height} (+{height - h0} since last poll)")
        else:
            ## Walk back from the stored height until a stored tip hash
            ## reappears on the current chain: that height is the fork.
            fork = None
            floor = max(0, h0 - REORG_MAX_DEPTH)
            for f in range(h0 - 1, floor - 1, -1):
                if f not in stored_by_height:
                    continue
                if f > height:
                    continue     ## above the new tip: not on this chain
                hdr = foreign.call("get_header", [f, None, None]) or {}
                if str(hdr.get("hash") or "").lower() == stored_by_height[f]:
                    fork = f
                    break
            depth = (h0 - fork) if fork is not None else None
            events.append({
                "detected": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(now)),
                "old_height": h0, "old_hash": x0,
                "new_height": height, "new_head": head,
                "fork_height": fork, "depth": depth})
            del events[:-100]
            add_tip()
            ## Ribbon: the replaced heights become a numbered side chain...
            if fork is not None:
                branch = int(state.get("next_branch", 2))
                state["next_branch"] = branch + 1
                side_mark = _BRANCH_MARKS[(branch - 2) % len(_BRANCH_MARKS)]
                state["sides"].append({"mark": side_mark, "start": fork + 1, "end": h0})
                del state["sides"][:-100]
                ## ...in a row of its own; the main row follows the new chain.
                state["ribbon"][:] = [e for e in state["ribbon"]
                                      if int(e["height"]) <= fork]
                _ribbon_extend(state, fork + 1, height, "1")
            else:
                ## Fork deeper than the search window: heights above the old
                ## tip are definitely on the new main chain regardless.
                _ribbon_extend(state, h0 + 1, height, "1")
            if depth is None:
                lines.append(f"REORG detected: stored head {x0[:16]}... not in "
                             f"chain; fork point deeper than {REORG_MAX_DEPTH} "
                             f"blocks or no overlap with observed tips")
            else:
                lines.append(f"REORG detected: depth {depth} "
                             f"(fork at height {fork}); "
                             f"blocks {fork + 1}..{h0} were replaced")
    return lines


def _print_reorg_ribbon(state, window=REORG_RIBBON_WINDOW):
    """Live chain drawing: one glyph per block across a sliding window,
    oldest on the left. Updates on every poll in --watch mode, so the
    main chain visibly grows (a new '1' roughly every minute on mainnet)
    and orphaned side chains hang below at the heights where they lived."""
    rb = state.get("ribbon") or []
    if not rb:
        return
    entries = rb[-window:]
    marks = {int(e["height"]): str(e["mark"])[:1] for e in entries}
    lo, hi = min(marks), max(marks)
    ## A side chain can reach above the new tip: widen the drawing for it.
    sides = [e for e in state.get("sides") or []
             if int(e["end"]) >= lo and int(e["start"]) <= hi]
    hi = max([hi] + [int(e["end"]) for e in sides])
    cols = range(lo, hi + 1)
    print(f"\n  chain ribbon (heights {lo}..{hi}, oldest -> newest, "
          "1 glyph = 1 block):")
    print("  main   : " + "".join(marks.get(h, ".") for h in cols))
    for e in sides:
        mark = str(e["mark"])[:1]
        print(f"  side {mark} : " + "".join(
            mark if int(e["start"]) <= h <= int(e["end"]) else " "
            for h in cols).rstrip())
    print("  (1 = main chain, 2/3/... = orphaned side chains, . = not observed)")


def _print_reorg_anatomy(ev):
    """Digit diagram of one reorg event: every glyph is one block, the digit
    names the branch it belonged to -- 1 = surviving chain, 2 = orphaned
    (replaced) blocks -- joined at the fork point '^'. ASCII only, so it
    renders identically in consoles, over SSH, and in redirected log files."""
    fork, old_h, new_h = ev.get("fork_height"), ev.get("old_height"), ev.get("new_height")
    if fork is None or old_h is None or new_h is None:
        ## Fork point beyond the search window: shape unknown, numbers only.
        print("  (fork diagram skipped: fork point beyond the search window)")
        return
    depth = ev.get("depth")
    depth_s = str(depth) if depth is not None else "unknown"
    lead = min(REORG_GRAPH_LEAD, int(fork))  ## context blocks before the fork
    main_full = max(0, int(new_h) - int(fork))   ## surviving blocks after fork
    orph_full = max(0, int(old_h) - int(fork))   ## orphaned blocks
    main_n = min(REORG_GRAPH_CAP, main_full)
    orph_n = min(REORG_GRAPH_CAP, orph_full)

    print(f"\n  reorg at {ev.get('detected')}: fork height {fork}, depth {depth_s}")
    print("  (one glyph per block: 1 = surviving chain, 2 = orphaned)")
    line1 = "1 " * lead + "^ " + "1 " * main_n + ("..." if main_full > REORG_GRAPH_CAP else "")
    line2 = "  " * lead + "| " + "2 " * orph_n + ("..." if orph_full > REORG_GRAPH_CAP else "")
    tail1 = f"<- surviving chain to head {new_h}"
    tail2 = f"<- {orph_full} block(s) replaced by the reorg"
    print(f"  {line1}  {tail1}")
    print(f"  {line2}  {tail2}")


def _print_reorg_depth_chart(events, max_width=REORG_BAR_WIDTH):
    """Bar chart in the termgraph style, in plain text: one row per event,
    bar length = reorg depth, one '#' per replaced block. The depth number
    is printed explicitly next to every bar, so a bar capped at max_width
    characters cannot misrepresent the magnitude; '...' marks the cap."""
    print("\n  reorg depths on record (newest first):")
    for ev in reversed(events):
        ts = ev.get("detected") or "?"
        d = ev.get("depth")
        if d is None:
            print(f"  {ts}  depth >{REORG_MAX_DEPTH}  (beyond search window)")
        else:
            d = int(d)
            bar = "#" * max(1, min(d, max_width))
            dots = "..." if d > max_width else ""
            print(f"  {ts}  depth {d:>4}  {bar}{dots}")


def _render_reorg_events(args, state):
    """Ribbon + event list + graphs, shared by the one-shot printer and the
    live dashboard so the two views cannot drift apart. The ribbon prints
    FIRST and on every render -- it is the growing main-chain picture;
    events are the exceptional overlays on top of it."""
    if not args.no_graph:
        _print_reorg_ribbon(state)
    events = state["events"]
    if not events:
        print("\nno reorg events on record yet")
        return
    print(f"\nreorg events on record ({len(events)}):")
    for ev in events[-args.show:]:
        d = ev.get("depth")
        ds = str(d) if d is not None else "deep/unknown"
        print(f"  {ev['detected']}  {ev['old_height']} -> {ev['new_height']}  "
              f"depth {ds}")
    if not args.no_graph:
        for ev in events[-args.show:]:
            _print_reorg_anatomy(ev)
        _print_reorg_depth_chart(events[-args.show:])


def _draw_reorg_dashboard(args, state, checks, interval, cycle_lines):
    """Clear the terminal and repaint the whole monitor view. Simplest robust
    redraw that works everywhere: cls on Windows, clear elsewhere. Every
    poll repaints, so the ribbon and graphs update the moment new data
    arrives."""
    os.system("cls" if os.name == "nt" else "clear")
    bar = "=" * 72
    print(bar)
    print(f"grin_wand reorg monitor -- poll {interval:g}s -- Ctrl+C to stop")
    print(f"node {args.url} | checks {checks} | "
          f"time {time.strftime('%H:%M:%S UTC', time.gmtime())}")
    print(bar)
    print("latest cycle:")
    for line in cycle_lines:
        print(f"  {line}")
    _render_reorg_events(args, state)


def cmd_reorg(args):
    foreign = _rpc("foreign", args)
    path = pathlib.Path(args.file)
    state = _load_reorg_state(path, args.reset)

    ## ----- live monitor mode: run until killed -------------------------
    if args.watch is not None:
        interval = float(args.watch)
        if interval <= 0:
            raise ValueError("--watch interval must be positive seconds")
        checks = 0
        try:
            while True:
                try:
                    cycle_lines = _reorg_cycle(args, foreign, state)
                except GrinError as exc:
                    ## Node dropped: keep the monitor alive and show why.
                    cycle_lines = [f"error: {exc}",
                                   "waiting for the node to come back..."]
                _save_reorg_state(path, state)
                checks += 1
                _draw_reorg_dashboard(args, state, checks, interval, cycle_lines)
                time.sleep(interval)
        except KeyboardInterrupt:
            ## Leave the state file intact and exit cleanly.
            print("\nmonitor stopped (state saved in "
                  f"{path}). Press Enter to close." if sys.stdin.isatty() else
                  f"\nmonitor stopped (state saved in {path}).")
            return 0

    ## ----- one-shot mode: one cycle, print, exit (cron-friendly) -------
    cycle_lines = _reorg_cycle(args, foreign, state)
    _save_reorg_state(path, state)
    for line in cycle_lines:
        print(line)
    _render_reorg_events(args, state)
    return 0


###############################
## CLI command: info (ASCII art)
###############################

GRIN_ASCII = r"""
                               ______
                        __g@@@@@@@@@@@@@@g__
                    _g@@@@@@@@@@@@@@@@@@@@@@@@g_
                 ,g@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@g_
               _@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@_
             ,@@@@@@" \@@@B""@@@@@@@@@@@@@@@@@@@P  |@@_
            /@@@@@D    0@W    @@@@@F '@@@W  "@@9   |@@@b
           g@@@@@@      @      @@@@]   @8     @    [@@@@@
          g@@@@@@       '      '@@@B   '           @@@@@@@
         /@@@@@@8    ,          @@@@              ,@@@@@@@g
         @@@@@@@     @     A@   @@@@@      @      @@@@@@@@@
        !@@@@@@@    /@@   /@@b  @@@@@a    {@l    @@@@@@@@@@]
        @@@@@@@@,  /@@@@@@@@@@@W@@@@@@a _@@@@   @@@@@@@@@@@@
        @@@@@@@@@_@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@
        0@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@
        !@@@,   "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@D>      @@@|
         @@@@     @@@@@@@@@@@@@@@@@@@@@@@@@@@@{         @@@
         '@@@g     @@@@@@@@@@@@@@@@@@@@@@@@@@@@@@D     @@@F
          V@@@@     "@@@@@@@@@@@@@@@@@@@@@@@@@@@"     @@@D
           \@@@@_     "@@@@@@@@@@@@@@@@@@@@@@@"     _@@@P
            '@@@@g      `%@@@@@@@@@@@@@@@@@>       g@@@F
              %@@@@g_       '"4B@@@@@B="        _g@@@D
                0@@@@@g_                     _o@@@@B
                  <@@@@@@@g___         ___g@@@@@@P
                     "0@@@@@@@@@@@@@@@@@@@@@@B"
                         `"4B@@@@@@@@@@@P>"
"""

GRIN_TAGLINE = """
Electronic transactions for all.
        Without censorship or restrictions.

        Designed for the decades to come, not just for tomorrow. To be used by anyone, anywhere.
"""

GRIN_LINKS = """
https://grin.mw/
https://forum.grin.mw
https://github.com/mimblewimble/grin
"""


def cmd_info(args):
    """Decorative only: no node, no network, no arguments."""
    print(GRIN_ASCII)
    print(GRIN_TAGLINE)
    print(GRIN_LINKS)


###############################
## CLI command: help (grouped overview / per-command manual)
###############################

COMMAND_GROUPS = [
    ("## GRIN NODE OWNER API  (node control; secret file .api_secret)", [
        ("status", "node/sync status"),
        ("peers", "connected and known peers"),
        ("validate", "verify chain state"),
        ("compact", "compact chain state"),
        ("ban", "ban a peer"),
        ("unban", "unban a peer"),
    ]),
    ("## GRIN NODE FOREIGN API  (chain data; secret file .foreign_api_secret)", [
        ("tip", "chain tip"),
        ("version", "node + block header version"),
        ("block", "one block by height or hash"),
        ("header", "one header by height or hash"),
        ("blocks", "block/header range"),
        ("kernel", "locate a kernel by excess"),
        ("outputs", "outputs created in a height range"),
        ("pmmr", "PMMR indices for a height range"),
        ("utxo", "scan unspent outputs"),
        ("mempool", "pool sizes + unconfirmed txs"),
        ("push-tx", "broadcast a transaction JSON file"),
        ("difficulty", "network difficulty (total + recent block trend, --graph sparkline)"),
    ]),
    ("## EXTRA FUNCTIONALITY  (probes, market data, watchers, decoration)", [
        ("peer", "is one specific peer online? (P2P handshake + owner API)"),
        ("peerreport", "all peers as markdown table (+geo, +HTML map)"),
        ("raw", "call any JSON-RPC method directly (--api foreign|owner)"),
        ("price", "grin price in BTC and USD (CoinGecko, no node needed)"),
        ("summary", "network stats from world.grin.money (+ sync-lag check)"),
        ("reorg", "live chain ribbon + reorg monitor (--watch) or one-shot (cron)"),
        ("info", "ASCII art of the Grin cat + motto + links"),
        ("help", "this overview, or the manual of one command"),
    ]),
]

HELP_TEXTS = {
    "status": HELP_STATUS, "tip": HELP_TIP, "version": HELP_VERSION,
    "block": HELP_BLOCK, "header": HELP_HEADER, "blocks": HELP_BLOCKS,
    "kernel": HELP_KERNEL, "outputs": HELP_OUTPUTS, "pmmr": HELP_PMMR,
    "utxo": HELP_UTXO, "mempool": HELP_MEMPOOL, "push-tx": HELP_PUSH_TX,
    "difficulty": HELP_DIFFICULTY, "peers": HELP_PEERS, "peer": HELP_PEER,
    "peerreport": HELP_PEERREPORT, "validate": HELP_VALIDATE,
    "compact": HELP_COMPACT, "ban": HELP_BAN, "unban": HELP_UNBAN,
    "raw": HELP_RAW, "price": HELP_PRICE, "summary": HELP_SUMMARY,
    "reorg": HELP_REORG, "info": HELP_INFO, "help": HELP_HELP,
}


def grouped_overview_text():
    """The literal-section overview: each "## ..." heading framed by bars so
    it jumps out of the terminal. Shared by `help`, `-h/--help` epilog."""
    bar = "=" * 72
    lines = [
        "usage: python grin_wand.py [--url URL] [--node-dir DIR] COMMAND [args]",
        "",
        "global options:",
        "  --url URL          node base URL (default: found via server.toml or",
        f"                     environment; fallback {URL_FALLBACK})",
        "  --node-dir DIR     node directory holding the secret files",
        "                     (default: server.toml's directory, else ~/.grin/<chain>)",
        "  --network NAME     mainnet/testnet/floonet (node defaults + peer probe)",
        "  --timeout SECONDS  P2P probe timeout",
        "  --gui              open a graphical page in the browser (no COMMAND)",
        "",
    ]
    for title, items in COMMAND_GROUPS:
        lines.append(bar)
        lines.append(title)
        lines.append(bar)
        for name, desc in items:
            lines.append(f"  {name:<12} {desc}")
        lines.append("")
    lines.append("Per-command manuals with example + equivalent curl call:")
    lines.append("  python grin_wand.py help <command>    (same as <command> --help)")
    lines.append("  curl lines are generated for this platform "
                 + ("(curl.exe, PowerShell Get-Content, JSON body piped via "
                    "stdin)" if IS_WINDOWS else "(curl, $(cat ...))")
                 + " and use the discovered node dir:")
    lines.append(f"  {DEFAULT_DIR}")
    return "\n".join(lines)


def cmd_help(args):
    """`help`           -> the grouped overview with literal "## ..." sections
    `help <command>` -> that command's full manual page (= `<command> --help`)"""
    if args.command:
        if args.command not in HELP_TEXTS:
            known = ", ".join(sorted(HELP_TEXTS))
            raise SystemExit(f"unknown command {args.command!r}. Known commands:\n{known}")
        print(HELP_TEXTS[args.command])
        return 0
    print(grouped_overview_text())
    return 0


###############################
## Graphical page (--gui)
###############################
## `python grin_wand.py --gui` opens a local page with the commands as forms.
## The page only builds a command line, starts this same file with it and
## shows the output, so every result comes from the commands above. The exact
## command is printed above each result.
##
## Safety: the server listens on 127.0.0.1 only, every request needs the
## random key from the address, requests for another host name are refused,
## and only the commands listed below can be started (never through a shell).

import hmac
import http.server
import secrets
import shlex
import subprocess
import tempfile
import threading
import webbrowser

GUI_PROGRAM = pathlib.Path(__file__).resolve()
GUI_MAX_BODY = 8 * 1024 * 1024
GUI_KEY = secrets.token_urlsafe(24)

## Field: (label, flag, kind, default). flag None = positional argument.
## kind: "text", "int", "bool" or "file" (the browser sends its content).
## A field whose label ends with "*" must be filled in.
## Command: (name, title, what it does, fields, question to confirm or None)
GUI_GROUPS = [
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
GUI_COMMANDS = {c[0]: c for _, items in GUI_GROUPS for c in items}


def gui_build_args(name, values):
    """Turn the values of the form into command line arguments."""
    flags, positional = [], []
    for (label, flag, kind, _), value in zip(GUI_COMMANDS[name][3], values):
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


class GuiRunner:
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
            for i, field in enumerate(GUI_COMMANDS[name][3]):
                if field[2] == "file" and str(values[i]).strip():
                    handle, temporary = tempfile.mkstemp(suffix=".json")
                    with os.fdopen(handle, "w", encoding="utf-8") as out:
                        out.write(values[i])
                    values[i] = temporary
            args = options + gui_build_args(name, values)
            shown = subprocess.list2cmdline(args) if os.name == "nt" else shlex.join(args)
            send(f"$ python {GUI_PROGRAM.name} {shown}\n\n")
            process = self.process = subprocess.Popen(
                [sys.executable, str(GUI_PROGRAM)] + args, stdin=subprocess.DEVNULL,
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


GUI_RUNNER = GuiRunner()


class GuiHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def allowed(self, key):
        host = f"127.0.0.1:{self.server.server_port}"
        return self.headers.get("Host") == host and hmac.compare_digest(
            (key or "").encode(), GUI_KEY.encode())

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
        data = json.dumps({"key": GUI_KEY, "groups": GUI_GROUPS, "wand": GUI_WAND_IMAGE,
                           **self.server.start_values}).replace("<", "\\u003c")
        policy = (f"default-src 'none'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; "
                  "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; "
                  "frame-ancestors 'none'")
        self.reply(200, GUI_PAGE.replace("@NONCE@", nonce).replace("@DATA@", data), "text/html",
                   [("Content-Security-Policy", policy), ("Referrer-Policy", "no-referrer")])

    def do_POST(self):
        size = self.headers.get("Content-Length", "")
        if not self.allowed(self.headers.get("X-Key")):
            self.reply(403, "forbidden")
            return
        if not size.isdigit() or int(size) > GUI_MAX_BODY:
            self.reply(413, "The request is too large.")
            return
        body = self.rfile.read(int(size))
        if self.path == "/stop":
            GUI_RUNNER.stop()
            self.reply(200, "ok")
            return
        try:
            request = json.loads(body)
            name, values = request["command"], request["values"]
            if self.path != "/run" or len(values) != len(GUI_COMMANDS[name][3]):
                raise ValueError("unknown command")
            gui_build_args(name, values)            ## check the form before starting
            options = list(self.server.extra_options)
            for flag, key in (("--url", "url"), ("--node-dir", "dir")):
                value = str(request.get(key) or "").strip()
                if value:
                    options.append(f"{flag}={value}")
        except (ValueError, KeyError, TypeError) as exc:
            self.reply(400, str(exc))
            return
        if not GUI_RUNNER.lock.acquire(blocking=False):
            self.reply(409, "Another command is still running.")
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()                  ## HTTP/1.0: ends when we close
            GUI_RUNNER.run(options, name, values, lambda text: self.wfile.write(text.encode()))
        except OSError:
            pass                                ## the browser went away
        finally:
            GUI_RUNNER.lock.release()


GUI_PAGE = r"""<!DOCTYPE html>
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
$('url').value = DATA.url; $('dir').value = DATA.dir;
run();
$('logo').src = DATA.wand;
</script></body></html>
"""

## The wand from the grin_wand banner (WebP, base64).
GUI_WAND_IMAGE = "data:image/webp;base64," + """
UklGRsAJAABXRUJQVlA4WAoAAAAgAAAAXAAA9wEASUNDUMgBAAAAAAHIAAAAAAQwAABtbnRyUkdCIFhZWiAH4AABAAEAAAAAAABh
Y3NwAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAQAA9tYAAQAAAADTLQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAlkZXNjAAAA8AAAACRyWFlaAAABFAAAABRnWFlaAAABKAAAABRiWFlaAAABPAAAABR3dHB0AAAB
UAAAABRyVFJDAAABZAAAAChnVFJDAAABZAAAAChiVFJDAAABZAAAAChjcHJ0AAABjAAAADxtbHVjAAAAAAAAAAEAAAAMZW5VUwAA
AAgAAAAcAHMAUgBHAEJYWVogAAAAAAAAb6IAADj1AAADkFhZWiAAAAAAAABimQAAt4UAABjaWFlaIAAAAAAAACSgAAAPhAAAts9Y
WVogAAAAAAAA9tYAAQAAAADTLXBhcmEAAAAAAAQAAAACZmYAAPKnAAANWQAAE9AAAApbAAAAAAAAAABtbHVjAAAAAAAAAAEAAAAM
ZW5VUwAAACAAAAAcAEcAbwBvAGcAbABlACAASQBuAGMALgAgADIAMAAxADZWUDgg0gcAAHAwAJ0BKl0A+AE+qVSlTSYko6IkErmI
wBUJY27hdVEIHV2Qcw+qf3F73b/QLenv/Xel96fPSXzm3+//bn3F9DB6wXoKfsd63HrJ/4/Jj2c9+/mKCTnxqAu0H+U40t8jsz1U
5ArO8+gc8VqONpxGiHI4ODwZWoOQY/8GiDNIrVGXPRZFNqyMvPap6UppYTYf3KMOxBIjt5JublNXX3XAYEMzpkQkvqtt0+KoH94Y
0uJWtYfRQR3QydWHTIjRFjtubkH3Evn5QxpIO+0Od5WzTChEPWyNpnPfzLgO/OD1LuCVeyCRm/5ngSgYH3EsIDgny43Q/TgcvnSv
K7LCe66v6S+pXzTXaI81UxoypdmySvbAMjIYiBOvVARV8TVo4WUG6vP7n9PZoHgSyI13zglJobTw1vdeM+6qyfchf72CWmU35oXr
I+xByeg7IH2hccAmfCRwPEwEC5zPtKKL6MTrs0oJDGWPcovy6c70mP4QDgkzpNW98Z2iX/bXsHRsP8TIovTlBNAzvvGzbMKEAAD+
/1yJ/bZrHbMmRbtijmUY7b+KCboCX9Bx/78oDITDNhJdDZjYAb+k9yHTGqmYtkPHmL9VqL5GNhEyQwE89kV+PSSJA8Ea8eyhB3F8
f9oclqCSdZdc8pl3G81MKaHSBEW8dt3v1bV6We69RNHDBQHmm3CPpkGVdgakviGZgFPGorLGDqxNf3lnawtanyGa61+50Cz+XWJL
rLMShrhnUcqHqUwwaHIdUdgHNaMKoDNRG85W2HsS2EERNWkKccH6GPp0T8ssli0j6rGHyuJrw2gJFmKnaK4vywhAdpguMmXhfOK7
GGtHuV+hxFhCTWjfcJHHe8zBkA8fw5Ux21AvqhSMrJikSCfeDqlhnSKHOFSQczo+CaVGIotslOZuRos8YHVzyMg0yA/uZzM1zhJw
S5QJg7Ik7CssK06cJ62w8oD8aBb6c2v6vSoCxOt/9c4FXKkH4j51WnBKb/YfF3dZdCJkG55Z/oFgNFdJzWT9Nj37Oglk5fNkbKzO
bHRmIa0pW+T/n5XKAJ0Qjat4PNqmpq1th+q8Ja2R5oddWXOomctEouAdoG0Shc663Xy7bDk8vPqY2MM/D5brA0ddtXORpaV8eDA3
Lo/Y/fKL6nf817Ff7pJ8Y6rUtrasb6zz0E2Ta9O6c9ihzmXTcW8losW7AAMlIA6YE/DT0em4sqKRJ53iapMA/6v4llEatf8BVoMq
pFX4HbJeOEQ7lnRFYrnuAV3Xr8TCjr2LVcylT0ZwwLr7FTJx8Rdwb2ET2nliOPzTSbeUys4PIegR/ndOdxZuVMPvKumC2ddhzxwD
rvzdr82qhdyX6qqBKksCBBqz7GCNe2bKWgA9G6LfLDg520AwsT4JP0cpx00mJsN8yicWmbad9AcO9D2KdE0WYeL1CC571fi9yvDt
5P5zoMjQhpQMiTLnAlgnB2b2w+3rEL5B0rVaa04XfUZUajBQUuCwm+kZw+OG6KBBIOiGWg9yLL+Vg/aQixuqgEfK835JASNiKdJ7
a8Nid/VLVQBmLoWIzSirMISZ78wujXc9t+3ExXiEBVfzbZzcEOYCtvePMlMYD0j3XhoC/ojlpAdiSYfFBHl+6zLP2hqEpPXFIJb2
qCGoLXnJ8VF/zLkTR3GaLCEvBKkV7TV+0UTiXPnsZOaexnUpblrmNnME6soLWhKlvOMrH5o97U9jU0K2L2+zZy3O3saxujTXoT9f
0TWXGnyU3MzBDgA2TeyDln92Fb37mzfzNaYD9tD1dg2jy27ONu7YS22uGgrQQrb73H0Ebhu0RRZbYJnkaw2dU1Q9znu9XZI1eTpx
tXmLRWyZ2doqLhnMQtPBjgJZu8OxKVodsgjcWQ++dU8mQle9f6LJLvnEid8Y4RERyIJbGCYeMTqIGsM0Dgxm0jmZSMKQkhg5vYz7
byK0NDLPGEPRruq9tZawz8sRRFnYH4m9BA6ps0/idXztKpVxHg2JPbAsn/3PVanknAvkJUMyLKf196ZoNJqCMvNPcExTd9DBxfI3
NuNvICLAI2QkCiFdzymIsJYEi1aN3S4Em7heVgM6RodYrVuP1+USHqaGVZhA/bOIl0oVQQtVWgahcpzyqEdw8mGqBi3shgS3MQQ+
isHMdKEQLEWh1PdIN8pmwxBkwOvijMDqGkC6Io+gfBgLiCZtcJ/nKEr0rBeZHbBoeNr0lxU3H7cLvB7dB+M+/21lx5ht2IpmZMQx
Rjd3D8alF3AJDMuiCUF6DtxUjF62lHhEO9psVbZ0pSGqmls0LBq+zBuoxUEMNNMQbNzOWm9JzjMX1op1H0KJN3RQnyHJoPvf/iPd
RWF55fEjX9L6xbf3Kc6gOIuZzzUWhx4W2H3sDVtbMMT5xisJDHdssK3zFRlnOeUssLX/Tbi/XxNxP3AgKyawda1j4kAYBgJTHq9M
vmvxU4zWF3o/EOWXxxqZu49Hw+iL2fBndsJ80uglpfaTKrHo22Hfnhr5x2qHfu55vR0hOU7UxDefSQWz7DsWr6T9sl2r8Fmmj6PD
Bsck+jttfNxR2/1I/3GIo7C08ZmyUPrEUpdW96l9uleR9BEP58754H8ikTLcBsQzyxvOf9zkP7eVTaN7FrVkyMMYQZ9eC/8O12Rl
PmVztMv0JjDm3OJDJvavtoJTj0SHnsTagmAAAAA=
""".replace("\n", "")


def run_gui(args):
    """Serve the page until Ctrl+C. Global options given next to --gui are
    kept: --url/--node-dir fill the fields, --network/--timeout are passed on
    to every command."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), GuiHandler)
    server.daemon_threads = True
    server.start_values = {
        "url": args.url if args.url != DEFAULT_URL else "",
        "dir": args.node_dir if args.node_dir != str(DEFAULT_DIR) else ""}
    server.extra_options = []
    if args.network != "mainnet":
        server.extra_options.append(f"--network={args.network}")
    if args.timeout != 10.0:
        server.extra_options.append(f"--timeout={args.timeout:g}")
    address = f"http://127.0.0.1:{server.server_port}/?key={GUI_KEY}"
    print(f"Grin wand page: {address}\nPress Ctrl+C to stop.", flush=True)
    if not args.no_browser:
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        GUI_RUNNER.stop()
        server.server_close()
    return 0


###############################
## Argument parsing and dispatch
###############################

COMMANDS = {
    "status": cmd_status,
    "tip": cmd_tip,
    "version": cmd_version,
    "block": cmd_block,
    "header": cmd_header,
    "blocks": cmd_blocks,
    "kernel": cmd_kernel,
    "outputs": cmd_outputs,
    "pmmr": cmd_pmmr,
    "utxo": cmd_utxo,
    "mempool": cmd_mempool,
    "push-tx": cmd_push_tx,
    "difficulty": cmd_difficulty,
    "peers": cmd_peers,
    "peer": cmd_peer,
    "peerreport": cmd_peerreport,
    "validate": cmd_validate,
    "compact": cmd_compact,
    "ban": cmd_ban,
    "unban": cmd_unban,
    "raw": cmd_raw,
    "price": cmd_price,
    "summary": cmd_summary,
    "reorg": cmd_reorg,
    "info": cmd_info,
    "help": cmd_help,
}


class _NetworkAction(argparse.Action):
    """--network also selects that network's node directory and URL, unless
    they are given explicitly (before or after it)."""

    def __call__(self, parser, namespace, value, option_string=None):
        setattr(namespace, self.dest, value)
        if value == NETWORK_DEFAULT:
            return
        node_dir, url = network_defaults(value)
        if namespace.node_dir == str(DEFAULT_DIR):
            namespace.node_dir = str(node_dir)
        if namespace.url == DEFAULT_URL:
            namespace.url = url


def build_parser():
    ap = argparse.ArgumentParser(
        description="grin_wand: a dependency-free magic wand for a Grin node "
                    "-- chain queries, P2P liveness probes, network reports, "
                    "market data, a live reorg monitor and an 'info' mascot.",
        epilog=grouped_overview_text(),
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default=DEFAULT_URL,
                    help="node base URL (default: %(default)s; from server.toml "
                         "or env GRIN_NODE_URL when found)")
    ap.add_argument("--node-dir", default=str(DEFAULT_DIR),
                    help="node directory holding the secret files (default: "
                         "%(default)s; server.toml's directory when found, "
                         "else the OS home dir ~/.grin/<chain>)")
    ap.add_argument("--network", choices=("mainnet", "testnet", "floonet"),
                    default=NETWORK_DEFAULT, action=_NetworkAction,
                    help="network: peer probe magic/P2P port, and the default "
                         "node directory and URL (default: %(default)s)")
    ap.add_argument("--timeout", type=float, default=10.0,
                    help="timeout in seconds for the peer P2P probe (default: %(default)s)")
    ap.add_argument("--genesis", help="peer probe: override genesis hash for the Hand")
    ap.add_argument("--height", type=int, help="peer probe: override our height")
    ap.add_argument("--difficulty", type=int, help="peer probe: override our total difficulty")
    ap.add_argument("--gui", action="store_true",
                    help="open a graphical page in the browser instead of "
                         "running one command")
    ap.add_argument("--no-browser", action="store_true",
                    help="with --gui: only print the address of the page")
    sub = ap.add_subparsers(dest="cmd", metavar="COMMAND")

    def add(name, help_line, help_text):
        return sub.add_parser(name, help=help_line, description=help_line,
                              epilog=help_text,
                              formatter_class=argparse.RawDescriptionHelpFormatter)

    add("status", "node/sync status (owner API)", HELP_STATUS)
    add("tip", "chain tip (foreign API)", HELP_TIP)
    add("version", "node + block header version (foreign API)", HELP_VERSION)
    p = add("block", "one block by height or hash", HELP_BLOCK)
    p.add_argument("ref")
    p.add_argument("--raw", action="store_true", help="dump the full JSON block")
    p = add("header", "one header by height or hash", HELP_HEADER)
    p.add_argument("ref")
    p = add("blocks", "block/header range", HELP_BLOCKS)
    p.add_argument("start", type=int)
    p.add_argument("end", type=int)
    p.add_argument("--max", type=int, default=100)
    p.add_argument("--proof", action="store_true")
    p = add("kernel", "locate a kernel by excess (hex)", HELP_KERNEL)
    p.add_argument("excess")
    p = add("outputs", "outputs created in a height range", HELP_OUTPUTS)
    p.add_argument("start", type=int)
    p.add_argument("end", type=int)
    p.add_argument("--proof", action="store_true")
    p.add_argument("--merkle", action="store_true")
    p = add("pmmr", "PMMR indices for a height range", HELP_PMMR)
    p.add_argument("start", type=int)
    p.add_argument("end", type=int, nargs="?", default=None)
    p = add("utxo", "scan unspent outputs", HELP_UTXO)
    p.add_argument("--page", type=int, default=1000, help="outputs per request")
    p.add_argument("--limit", type=int, default=0, help="stop after N outputs (0 = all)")
    p.add_argument("--proof", action="store_true", help="include rangeproofs")
    p.add_argument("--sum", action="store_true", help="also show the total supply, calculated from the height")
    add("mempool", "pool sizes and unconfirmed transactions", HELP_MEMPOOL)
    p = add("push-tx", "broadcast a transaction JSON file", HELP_PUSH_TX)
    p.add_argument("file")
    p.add_argument("--fluff", action="store_true", help="skip Dandelion relay")
    p = add("difficulty", "network difficulty (total + recent block trend)",
            HELP_DIFFICULTY)
    p.add_argument("--blocks", type=int, default=30,
                   help="recent headers to show (default: %(default)s)")
    p.add_argument("--graph", action="store_true",
                   help="also draw a one-line Unicode sparkline of the "
                        "per-block difficulty (oldest on the left)")
    add("peers", "connected and known peers (owner API)", HELP_PEERS)
    p = add("peer", "is one specific peer online?", HELP_PEER)
    p.add_argument("addr", help="host:port, e.g. 70.50.33.130:3414")
    p.add_argument("--no-probe", action="store_true",
                   help="only use the node's own view, skip the P2P probe")
    p = add("peerreport", "all peers: markdown table (+geo, +HTML map)",
            HELP_PEERREPORT)
    p.add_argument("--probe", type=int, default=10,
                   help="how many most-recently-active db peers to live-probe "
                        "via the P2P handshake (default: %(default)s)")
    p.add_argument("--limit", type=int, default=200,
                   help="how many db entries to list at most (default: %(default)s)")
    p.add_argument("--geo", action="store_true",
                   help="resolve country/city/coords via ip-api.com "
                        "(sends peer IPs to a third party)")
    p.add_argument("--map", metavar="FILE", default=None,
                   help="also write an interactive HTML map of the peers "
                        "(MapLibre GL + OpenFreeMap, no API key; "
                        "needs --geo for coordinates)")
    p.add_argument("--map-style", default=MAP_STYLE_DEFAULT,
                   metavar="NAME|URL",
                   help="basemap style for --map: one of "
                        f"{', '.join(sorted(MAP_STYLES))} "
                        "(OpenFreeMap styles, no API key; "
                        f"default: {MAP_STYLE_DEFAULT}) or a full MapLibre "
                        "style URL, e.g. a self-hosted OpenFreeMap instance")
    p = add("validate", "owner API: verify chain state", HELP_VALIDATE)
    p.add_argument("--assume-valid", dest="assume_valid", action="store_true",
                   default=False, help="assume rangeproofs/kernels valid (faster)")
    add("compact", "owner API: compact chain state", HELP_COMPACT)
    p = add("ban", "owner API: ban a peer", HELP_BAN)
    p.add_argument("addr")
    p = add("unban", "owner API: unban a peer", HELP_UNBAN)
    p.add_argument("addr")
    p = add("raw", "call any method with JSON params", HELP_RAW)
    p.add_argument("method")
    p.add_argument("params", nargs="?", default="[]")
    p.add_argument("--api", choices=("foreign", "owner"), default="foreign")
    add("price", "grin price in BTC and USD (CoinGecko)", HELP_PRICE)
    add("summary", "network stats from world.grin.money (+ sync-lag check)",
        HELP_SUMMARY)
    p = add("reorg", "watch the chain tip for reorgs (live --watch or one-shot)",
            HELP_REORG)
    p.add_argument("--watch", nargs="?", const=REORG_WATCH_DEFAULT,
                   type=float, default=None, metavar="SECONDS",
                   help="run live until Ctrl+C, repainting the dashboard every "
                        "poll (default interval: %(default)s s); optional value "
                        "sets the poll interval, e.g. --watch 30")
    p.add_argument("--file", default=REORG_STATE_DEFAULT,
                   help="state file for tips/events (default: %(default)s)")
    p.add_argument("--show", type=int, default=10,
                   help="how many past reorg events to list/draw (default: %(default)s)")
    p.add_argument("--reset", action="store_true",
                   help="forget stored tips/events and start fresh")
    p.add_argument("--no-graph", action="store_true",
                   help="skip the chain ribbon, fork diagrams and depth chart")
    add("info", "print ASCII art of the Grin cat + motto + links", HELP_INFO)
    p = add("help", "grouped overview, or the manual of one command", HELP_HELP)
    p.add_argument("command", nargs="?",
                   help="show this command's full manual page instead")
    return ap


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.gui:
        if args.cmd:
            parser.error("--gui is used without a command")
        return run_gui(args)
    if not args.cmd:
        parser.error("the following arguments are required: COMMAND (or --gui)")
    try:
        ret = COMMANDS[args.cmd](args)
        return 0 if ret is None else ret
    except GrinError as exc:
        msg = str(exc)
        print(f"error: {msg}", file=sys.stderr)
        if msg.startswith("cannot reach"):
            ## The raw WinError 10061 is opaque to most users; translate it.
            print(file=sys.stderr)
            print("hint: make sure your Grin node is running. Start it in the",
                  file=sys.stderr)
            print("node directory with `grin` (or `grin server run`), and check",
                  file=sys.stderr)
            print("that the API address/port match server.toml: "
                  "[server] api_http_addr.", file=sys.stderr)
        return 1
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
