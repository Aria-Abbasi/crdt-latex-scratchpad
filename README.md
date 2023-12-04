# CRDT LaTeX Scratchpad

A local-first collaborative Markdown + LaTeX editor. Two people can edit the same
paragraph offline, reconnect, and converge to the same document — because the document
*is* a Yjs CRDT, not a string the server overwrites.

```
Next.js 14 + Yjs + y-indexeddb + KaTeX  <--WebSocket-->  FastAPI relay + SQLite/PostgreSQL
```

## Why

Real-time editors usually start with "broadcast the textarea value". That approach
loses characters under latency, resurrects deleted text after a reconnect, and makes
offline editing impossible. This project starts from the opposite direction:

- Every keystroke becomes a **commutative Yjs update**, applied locally first.
- The server is a **relay and log**, never an authority over content.
- Offline edits live in **IndexedDB**, queue while disconnected, and merge on reconnect.
- Snapshots are **ordered update sets** with a retention limit, so history is bounded and
  a fresh client can rebuild the document from the snapshot plus the remaining log.

## Architecture

```mermaid
flowchart LR
    subgraph Browser
        TA[Textarea] --> YT[Y.Text]
        YT --> YD[Y.Doc]
        YD <--> IDB[(IndexedDB y-indexeddb)]
        YD <--> WS[RoomProvider]
        YD --> MD[Markdown + KaTeX renderer]
        MD --> PV[Split-pane preview]
        YD --> EXP[.md / .tex export]
    end
    WS <-->|binary Yjs frames| RELAY[FastAPI /ws/rooms/:id]
    RELAY <--> HUB[RoomHub: replay + presence]
    HUB <--> REPO[Repository]
    REPO <--> DB[(SQLite WAL / PostgreSQL)]
    HUB --> SNAP[Debounced snapshot flusher]
    SNAP --> DB
    API[REST snapshot API] <--> REPO
```

## Wire protocol

The relay speaks the same primitive encodings as Yjs/lib0, so stock Yjs updates travel
unchanged:

| Layer | Encoding |
| --- | --- |
| `varuint` | unsigned LEB128, capped at `Number.MAX_SAFE_INTEGER` |
| `varbytes` | `varuint` length followed by raw bytes |
| frame | `varuint` message type + payload |
| sync | `varuint` subtype (0 step1, 1 step2, 2 update) + `varbytes` update |
| awareness | `varuint` client count, then per client `clientID`, `clock`, `varbytes(JSON)` |
| control | JSON object: `hello`, `welcome`, `need_state`, `replay_done`, `error` |
| snapshot | `CLS1` magic + `varuint` count + `count × varbytes(update)` |

A client connects, sends:

```json
{"type": "hello", "protocol": 1, "since": 0}
```

The hub replies with a `welcome` (room, seq, snapshot version, clients), replays the
ordered snapshot plus the remaining update log as sync frames, emits `replay_done`, then
broadcasts awareness. Local edits are sent as sync-update frames; inbound updates are
applied with `origin = "remote"` so they are never echoed back.

## Convergence and snapshots

Yjs updates form a join-semilattice: applying the same set in any order yields the same
document. The server therefore never rewrites an update; it assigns a monotonically
increasing sequence number and appends it to the durable log.

A debounced flusher (quiet period `SNAPSHOT_DEBOUNCE_MS`, hard cap
`SNAPSHOT_MAX_DELAY_MS`) folds the log into a new snapshot version (an ordered
update list; `SNAPSHOT_RETENTION` bounds how many versions are kept):

```
snapshot_vN = apply(all updates with seq <= N)
```

The raw log entries covered by that snapshot are deleted, and the snapshot payload is
stored as `CLS1 + count + updates`. Restoring version `v` in the UI does **not** mutate
history: it loads the snapshot into a temporary document, diffs the text against the
current document, and applies that diff as a new edit — so peers see the restore and the
CRDT keeps a valid causal history.

Presence uses the y-protocols awareness shape:

```json
{"user": {"name": "Ada", "color": "#2563eb"}, "cursor": {"anchor": 12, "head": 18}}
```

## Editor

- **Split pane** — Markdown source on the left, live KaTeX preview on the right.
- **Math** — `$inline$` and `$$display$$` are extracted before block parsing, rendered
  with KaTeX, and restored as HTML (raw HTML in the document is escaped).
- **Callouts** — `> [!THEOREM]`, `[!NOTE]`, `[!WARNING]`, `[!LEMMA]`, `[!TIP]`.
- **Presence** — collaborator avatars from merged awareness frames (cursor offsets are
  carried in the frame and available to render as flags).
- **History drawer** — snapshot versions, sizes, labels, and one-click restore.
- **Exports** — deterministic Markdown and a standalone `article` LaTeX document with
  `amsmath`, `amssymb`, and `hyperref`.
- **Offline** — `y-indexeddb` persists the document per room; a reconnect replays only
  what the server has that the client lacks.

## Quickstart

```bash
git clone https://github.com/Aria-Abbasi/crdt-latex-scratchpad.git
cd crdt-latex-scratchpad

make install          # Python deps + web npm install
make test             # pytest + vitest
make run              # FastAPI on :8000

# in another terminal
cd web && npm run dev  # Next.js on :3000
```

Open two browser windows at `http://localhost:3000/?room=demo-room`, type in both, and
watch the documents converge. Set `ROOM_TOKEN` to require a shared token.

Docker:

```bash
docker compose up --build
```

## Environment variables

| Variable | Default | Description |
| --- | --- | --- |
| `HOST` | `127.0.0.1` | Uvicorn bind address |
| `PORT` | `8000` | Uvicorn port |
| `DATABASE_URL` | `sqlite:///./scratchpad.db` | SQLite (WAL) or PostgreSQL URL |
| `CORS_ORIGINS` | `http://localhost:3000,http://127.0.0.1:3000` | Allowed browser origins |
| `ROOM_TOKEN` | empty | Shared token required on WebSocket/API when set |
| `SNAPSHOT_DEBOUNCE_MS` | `2000` | Quiet period before a snapshot flush |
| `SNAPSHOT_MAX_DELAY_MS` | `15000` | Maximum age of an unflushed update log |
| `SNAPSHOT_RETENTION` | `50` | Snapshot versions kept per room |
| `MAX_FRAME_BYTES` | `262144` | Largest accepted frame/update |
| `MAX_FRAMES_PER_SECOND` | `120` | Per-connection token bucket refill |
| `MAX_ROOM_CLIENTS` | `32` | Concurrent WebSocket clients per room |
| `MAX_SNAPSHOT_BYTES` | `67108864` | Largest snapshot the API returns |
| `LOG_LEVEL` | `INFO` | `DEBUG`/`INFO`/`WARNING`/`ERROR`/`CRITICAL` |
| `LOG_FORMAT` | `text` | `json` or `text` |
| `NEXT_PUBLIC_API_URL` | `http://localhost:8000` | Browser REST base URL |
| `NEXT_PUBLIC_WS_URL` | `ws://localhost:8000` | Browser WebSocket base URL |

## Security and performance trade-offs

- **Token, not identity.** `ROOM_TOKEN` is a shared secret checked with a constant-time
  comparison; it authorises the room, not a person. Deploy behind an SSO proxy if you
  need per-user identity.
- **Server sees plaintext.** This is a collaboration tool, not an E2EE messenger. TLS is
  expected in production; the server must read updates to store snapshots.
- **XSS boundary.** Markdown is rendered from escaped text; only KaTeX's generated HTML
  and a fixed set of tags are injected. Links are forced to `noopener noreferrer`.
- **Abuse limits.** Frame size, frame rate, room size, and snapshot size are bounded;
  the token bucket rejects floods before they reach the CRDT. Edits above 250 KB are
  rejected in the browser with an explicit message, and the client retains every update
  until the server acknowledges it with `applied`.
- **Snapshot cost.** Snapshotting is O(updates) and runs off the request path; a very busy
  room pays a bounded write amplification. Snapshots store the ordered update list, and
  `SNAPSHOT_RETENTION` bounds how many versions are kept; a Yjs-aware compactor would be
  needed to make stored bytes proportional to the document rather than its history.
- **SQLite vs PostgreSQL.** SQLite in WAL mode is the zero-dependency default and
  serialises writers. PostgreSQL is supported by the repository layer, but the WebSocket
  fan-out is in-process: run a single API worker or add a shared broker before scaling
  out, otherwise clients on different workers will not see each other live.

## Tests

```bash
make test            # pytest (server) + vitest (editor)
make lint            # ruff
```

The Python suite covers varint/varbytes framing, awareness decoding, room isolation,
broadcast, snapshot round-trips, restore, and concurrent merge convergence. The Vitest
suite covers the binary client, snapshot payloads, Markdown/KaTeX rendering, LaTeX
escaping, splice diffs, two-replica Yjs convergence, and the acknowledged outbox
(150 offline updates, lost in-flight retry, oversized-edit rejection, pre-welcome gating, advertised limits).

## Repository layout

```
server/
├── protocol.py     # varint/varbytes, sync, awareness, snapshot codecs
├── hub.py          # rooms, replay, presence fan-out, debounced flushing
├── ws.py           # /ws/rooms/{id} endpoint
├── api.py          # rooms + snapshot REST API
├── repository.py   # SQLAlchemy persistence and snapshot queries
├── models.py       # rooms, updates, snapshots
└── config.py       # validated environment settings
web/
├── src/lib/        # protocol client, provider, markdown/LaTeX, API client
├── src/app/        # Next.js app router page and styles
└── tests/          # vitest suites
tests/              # pytest suites
```

## License

MIT — see [LICENSE](LICENSE). Copyright (c) 2024 Aria Abbasi.
