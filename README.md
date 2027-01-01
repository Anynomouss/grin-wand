<img width="1456" height="729" alt="grin-wand-banner" src="https://github.com/user-attachments/assets/1839c9df-0aa2-4e9c-a1bc-a5f8dc863d1d" />


---

# **_grin_wand_** 🪄
A dependency-free magic wand for the [Grin](https://grin.mw/) node.
Grin wand allows you to: make chain queries, peer liveness probes, 
network reports, market data, a reorg watcher, and more. 
One Python file, **standard library only** — no `pip install`,
just Python 3.8+ and a copy of the script.

The goal is three fold: **power**, **convenience** and **education**, or daily node interaction.
Every command's `--help` (or `python grin_wand.py help <command>`)
ends with a usage example and the equivalent raw `curl` call. 

Chain-data examples use real mainnet values taken
from [grin-rfc 0007 (node API v2)](https://github.com/mimblewimble/grin-rfcs/blob/master/text/0007-node-api-v2.md).
If you are searching for a Python wrapper to make your own program that uses the grin node API
I recommend checking out [grinmw.py](https://github.com/grinfans/grinmw.py).

# Examples
```
# help / decoration (no node needed)
python grin_wand.py -h
python grin_wand.py help
python grin_wand.py help reorg
python grin_wand.py info

# --- GRIN NODE OWNER API ---
python grin_wand.py status
python grin_wand.py peers
python grin_wand.py validate --assume-valid
python grin_wand.py compact
python grin_wand.py ban 70.50.33.130:3414
python grin_wand.py unban 70.50.33.130:3414

# --- GRIN NODE FOREIGN API ---
python grin_wand.py tip
python grin_wand.py version
python grin_wand.py block 374274
python grin_wand.py block 000001e16cb374e38c979c353a0aaffbf5b939da7688f69ad99efda6c112ea9b
python grin_wand.py block 374274 --raw
python grin_wand.py header 00000100c54dcb7a9cbb03aaf55da511aca2c98b801ffd45046b3991e4f697f9
python grin_wand.py blocks 374274 376150 --max 2
python grin_wand.py kernel 09c868a2fed619580f296e91d2819b6b3ae61ab734bf3d9c3eafa6d9700f00361b
python grin_wand.py outputs 376150 376154
python grin_wand.py pmmr 374274 376150
python grin_wand.py utxo --limit 20
python grin_wand.py utxo --sum --page 1000
python grin_wand.py mempool
python grin_wand.py push-tx tx.json
python grin_wand.py push-tx tx.json --fluff
python grin_wand.py difficulty
python grin_wand.py difficulty --blocks 120

# --- EXTRA FUNCTIONALITY ---
python grin_wand.py peer 70.50.33.130:3414
python grin_wand.py peer 70.50.33.130:3414 --no-probe
python grin_wand.py peerreport --probe 10
python grin_wand.py peerreport --probe 20 --geo --map peers.html --limit 100
python grin_wand.py raw get_kernel '["09c868a2fed619580f296e91d2819b6b3ae61ab734bf3d9c3eafa6d9700f00361b", null, null]'
python grin_wand.py raw get_connected_peers --api owner
python grin_wand.py price
python grin_wand.py summary

# reorg watcher: one-shot (cron) vs live monitor
python grin_wand.py reorg
python grin_wand.py reorg --show 10
python grin_wand.py reorg --no-graph
python grin_wand.py reorg --reset
python grin_wand.py reorg --watch
python grin_wand.py reorg --watch 30

# global options (before the command)
python grin_wand.py --url http://127.0.0.1:3413 tip
python grin_wand.py --node-dir "C:\Grin\main" status
python grin_wand.py --network testnet peer 1.2.3.4:13414
```

## Graphical page

```
python grin_wand_gui.py
```

Opens a console-style page in your browser with the same commands as buttons
and forms. Standard library only. It shows the exact command above each
result, listens on 127.0.0.1 only and needs the random key from its address.

`python build_pyz.py` packs everything into one small file, `grin_wand.pyz`:

```
python grin_wand.pyz          # the page
python grin_wand.pyz tip      # the command line
```

## How it connects

A Grin node serves two JSON-RPC namespaces on one HTTP port (mainnet 3413):

| Namespace | Contents | Secret file |
| --- | --- | --- |
| `/v2/foreign` | chain data, outputs, tx broadcast | `.foreign_api_secret` |
| `/v2/owner` | status, peers, maintenance | `.api_secret` |

Both use HTTP Basic auth with user name `grin` and the secret file's content
as password. Secrets live in the **node directory**, next to `server.toml`.

### Node directory and URL defaults

The tool finds your node automatically, in this order of precedence:

1. `--url` / `--node-dir` on the command line
2. environment: `GRIN_NODE_URL` / `GRIN_HOME` / `GRIN_CHAIN`
3. `server.toml` in the **current directory** — if present, the API address
  is read from `[server] api_http_addr`
4. the per-user node directory `~/.grin/<chain>` — grin uses the home folder
  on every operating system (Windows: `C:\Users\<name>\.grin\main`,
  Linux: `/home/<name>/.grin/main`, macOS: `/Users/<name>/.grin/main`)

### Node not running?

If a command cannot reach the node, the tool prints the technical error plus
a plain-language hint: start the node with `grin` (or `grin server run`) in
the node directory, and check `[server] api_http_addr` in `server.toml`.
Commands that do not need a node (`price`, `summary`, `info`, `help`) keep
working regardless.

## Command reference

### GRIN NODE OWNER API

Node control — needs `.api_secret`.

| Command | Description |
| --- | --- |
| `status` | sync state, tip, connection count |
| `peers` | connected peers + peer database |
| `validate --assume-valid` | verify chain state |
| `compact` | compact chain state |
| `ban <addr:port>` | ban a peer |
| `unban <addr:port>` | lift a ban |

<details>
<summary><strong>curl equivalents (owner API)</strong> — click to expand, one command per line, hover a line for the copy button</summary>

```bash
curl -u grin:$(cat ~/.grin/main/.api_secret) -H 'Content-Type: application/json' -X POST --data '{"jsonrpc":"2.0","id":1,"method":"get_status","params":[]}' http://127.0.0.1:3413/v2/owner
curl -u grin:$(cat ~/.grin/main/.api_secret) -H 'Content-Type: application/json' -X POST --data '{"jsonrpc":"2.0","id":1,"method":"get_connected_peers","params":[]}' http://127.0.0.1:3413/v2/owner
curl -u grin:$(cat ~/.grin/main/.api_secret) -H 'Content-Type: application/json' -X POST --data '{"jsonrpc":"2.0","id":1,"method":"get_peers","params":[null]}' http://127.0.0.1:3413/v2/owner
curl -u grin:$(cat ~/.grin/main/.api_secret) -H 'Content-Type: application/json' -X POST --data '{"jsonrpc":"2.0","id":1,"method":"validate_chain","params":[true]}' http://127.0.0.1:3413/v2/owner
curl -u grin:$(cat ~/.grin/main/.api_secret) -H 'Content-Type: application/json' -X POST --data '{"jsonrpc":"2.0","id":1,"method":"compact_chain","params":[]}' http://127.0.0.1:3413/v2/owner
curl -u grin:$(cat ~/.grin/main/.api_secret) -H 'Content-Type: application/json' -X POST --data '{"jsonrpc":"2.0","id":1,"method":"ban_peer","params":["70.50.33.130:3414"]}' http://127.0.0.1:3413/v2/owner
curl -u grin:$(cat ~/.grin/main/.api_secret) -H 'Content-Type: application/json' -X POST --data '{"jsonrpc":"2.0","id":1,"method":"unban_peer","params":["70.50.33.130:3414"]}' http://127.0.0.1:3413/v2/owner
```

</details>

### GRIN NODE FOREIGN API

Chain data — needs `.foreign_api_secret`.

| Command | Description |
| --- | --- |
| `tip` | chain tip |
| `version` | node + block header version |
| `block <h\\|hash> [--raw]` | one block |
| `header <h\\|hash>` | just the header |
| `blocks <a> <b>` | block/header range |
| `kernel <excess-hex>` | locate a kernel |
| `outputs <a> <b>` | outputs created in a height range |
| `pmmr <start> [end]` | PMMR indices for a height range |
| `utxo [--sum] [--limit N]` | walk unspent outputs (full supply audit) |
| `mempool` | pool sizes + unconfirmed transactions |
| `push-tx <tx.json> [--fluff]` | broadcast a transaction |
| `difficulty [--blocks N]` | tip total difficulty + recent per-block trend |

<details>
<summary><strong>curl equivalents (foreign API)</strong> — click to expand, one command per line, hover a line for the copy button</summary>

```bash
curl -u grin:$(cat ~/.grin/main/.foreign_api_secret) -H 'Content-Type: application/json' -X POST --data '{"jsonrpc":"2.0","id":1,"method":"get_tip","params":[]}' http://127.0.0.1:3413/v2/foreign
curl -u grin:$(cat ~/.grin/main/.foreign_api_secret) -H 'Content-Type: application/json' -X POST --data '{"jsonrpc":"2.0","id":1,"method":"get_version","params":[]}' http://127.0.0.1:3413/v2/foreign
curl -u grin:$(cat ~/.grin/main/.foreign_api_secret) -H 'Content-Type: application/json' -X POST --data '{"jsonrpc":"2.0","id":1,"method":"get_block","params":[374274,null,null]}' http://127.0.0.1:3413/v2/foreign
curl -u grin:$(cat ~/.grin/main/.foreign_api_secret) -H 'Content-Type: application/json' -X POST --data '{"jsonrpc":"2.0","id":1,"method":"get_header","params":[null,"00000100c54dcb7a9cbb03aaf55da511aca2c98b801ffd45046b3991e4f697f9",null]}' http://127.0.0.1:3413/v2/foreign
curl -u grin:$(cat ~/.grin/main/.foreign_api_secret) -H 'Content-Type: application/json' -X POST --data '{"jsonrpc":"2.0","id":1,"method":"get_blocks","params":[374274,376150,2,false]}' http://127.0.0.1:3413/v2/foreign
curl -u grin:$(cat ~/.grin/main/.foreign_api_secret) -H 'Content-Type: application/json' -X POST --data '{"jsonrpc":"2.0","id":1,"method":"get_kernel","params":["09c868a2fed619580f296e91d2819b6b3ae61ab734bf3d9c3eafa6d9700f00361b",null,null]}' http://127.0.0.1:3413/v2/foreign
curl -u grin:$(cat ~/.grin/main/.foreign_api_secret) -H 'Content-Type: application/json' -X POST --data '{"jsonrpc":"2.0","id":1,"method":"get_outputs","params":[null,376150,376154,false,false]}' http://127.0.0.1:3413/v2/foreign
curl -u grin:$(cat ~/.grin/main/.foreign_api_secret) -H 'Content-Type: application/json' -X POST --data '{"jsonrpc":"2.0","id":1,"method":"get_pmmr_indices","params":[374274,376150]}' http://127.0.0.1:3413/v2/foreign
curl -u grin:$(cat ~/.grin/main/.foreign_api_secret) -H 'Content-Type: application/json' -X POST --data '{"jsonrpc":"2.0","id":1,"method":"get_unspent_outputs","params":[0,null,1000,false]}' http://127.0.0.1:3413/v2/foreign
curl -u grin:$(cat ~/.grin/main/.foreign_api_secret) -H 'Content-Type: application/json' -X POST --data '{"jsonrpc":"2.0","id":1,"method":"get_pool_size","params":[]}' http://127.0.0.1:3413/v2/foreign
curl -u grin:$(cat ~/.grin/main/.foreign_api_secret) -H 'Content-Type: application/json' -X POST --data '{"jsonrpc":"2.0","id":1,"method":"get_stempool_size","params":[]}' http://127.0.0.1:3413/v2/foreign
curl -u grin:$(cat ~/.grin/main/.foreign_api_secret) -H 'Content-Type: application/json' -X POST --data '{"jsonrpc":"2.0","id":1,"method":"get_unconfirmed_transactions","params":[]}' http://127.0.0.1:3413/v2/foreign
```

</details>

### EXTRA FUNCTIONALITY

| Command | Description |
| --- | --- |
| `peer <addr:port>` | is one peer online? Node view + live P2P handshake |
| `peerreport [--geo] [--map F]` | all peers as a markdown table; optional geolocation and a Leaflet HTML map |
| `raw <method> [params] --api` | call any JSON-RPC method directly |
| `price` | grin price in BTC and USD (CoinGecko, no node needed) |
| `summary` | network stats from world.grin.money + sync-lag check |
| `reorg [--file F] [--reset]` | watch the tip for reorgs (cron-friendly state file) |
| `info` | Grin cat, motto, links |
| `help [command]` | grouped overview, or one command's manual page |

<details>
<summary><strong>curl equivalents (external services)</strong> — click to expand, one command per line</summary>

```bash
curl 'https://api.coingecko.com/api/v3/simple/price?ids=grin&vs_currencies=btc,usd&include_24hr_change=true'
curl 'https://world.grin.money/api/summary'
```

There is no curl equivalent for `peer`, `peerreport`'s P2P probes or `info`:
the first two speak the binary Grin P2P protocol, the third only prints.

</details>

## Real mainnet examples

The chain-data examples in the help texts and above are **real mainnet
values** from [grin-rfc 0007](https://github.com/mimblewimble/grin-rfcs/blob/master/text/0007-node-api-v2.md)
(the same material the classic grinnode.live tutorials were built from):

| What | Value | Resolves to |
| --- | --- | --- |
| Block | height `374274` / hash `000001e16cb374e38c979c353a0aaffbf5b939da7688f69ad99efda6c112ea9b` | real mainnet block |
| Header | hash `00000100c54dcb7a9cbb03aaf55da511aca2c98b801ffd45046b3991e4f697f9` | block 374336 |
| Kernel | excess `09c868a2fed619580f296e91d2819b6b3ae61ab734bf3d9c3eafa6d9700f00361b` | coinbase kernel at height 374557 |
| Outputs | heights `376150`–`376154` | includes commits `09bab2bd...` / `08ecd94a...` |

So `python grin_wand.py header 00000100c54dcb7a9cbb03aaf55da511aca2c98b801ffd45046b3991e4f697f9`
is guaranteed to return a result on any synced mainnet node.

## Highlights

### Peer probing (`peer`, `peerreport`)

`peer` speaks the binary Grin P2P protocol to a peer's port 3414:
TCP connect → Hand → Shake → Ping → Pong. The verdict `ONLINE` means the
port answered; handshake and Pong lines characterise responsiveness (node
version, height vs. our tip, round-trip time). `peerreport` combines the
node's authoritative connected-peer list with peer-database memories and
optional live probes of the N most recently active entries (`--probe` —
keep it modest, aggressive probing risks peer bans). `--geo` resolves
locations via ip-api.com (peer IPs are sent to that third party — opt-in
for a reason), and `--map peers.html` writes a Leaflet map of the result.

### Difficulty

```
python grin_wand.py difficulty --blocks 60
```

Shows the accumulated total difficulty at the tip plus the per-block
difficulty of recent headers with a rising/steady/falling trend. Grin
recalculates difficulty every block, so the average is the signal, not any
single value.

### Reorg watcher

```
# crontab: check every minute
* * * * * cd /path/to/grin_wand && python grin_wand.py reorg >> reorg.log
```

Stores observed tips in `grin_reorgs.json`; if a previously observed head
disappears from the chain, headers are walked back to find the fork point
and the reorg depth. Events accumulate in the state file. Caveats: only
reorgs between two runs are visible, and sparse sampling can overestimate
depth.

### Price and network summary

`price` hits CoinGecko's public endpoint (BTC and USD, 24h change, plain
decimal formatting like `0.000000244745`); `summary` fetches curated stats
from world.grin.money (tip height, hashrate, difficulty, kernels, outputs,
mempool, UTXO set) and, when a node is reachable, shows your sync lag.

## Exit codes

`0` on success; `1` on transport/JSON-RPC/application errors (`peer` also
returns `1` when the verdict is OFFLINE/UNREACHABLE, handy for scripting).

## License

Apache License 2.0. Each source file carries the
SPDX header `# SPDX-License-Identifier: Apache-2.0`.
