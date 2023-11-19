"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import * as Y from "yjs";

import { Snapshot, base64ToBytes, checkpoint, listSnapshots, restoreSnapshot } from "@/lib/api";
import { exportLatex, exportMarkdown, renderMarkdown } from "@/lib/markdown";
import { ConnectionStatus, PresenceUser, RoomProvider } from "@/lib/provider";
import { decodeSnapshotPayload } from "@/lib/snapshot";
import { applySplice, colorFor, exceedsByteLimit, resolveInitialLimit, singleSplice } from "@/lib/text";

const TEMPLATE = `# Project notes

Welcome to the **local-first** scratchpad. Everything you type is persisted in
IndexedDB and synchronised as Yjs updates.

## Energy balance

For a closed system the first law reads $dU = \\delta Q - \\delta W$.

$$
E = mc^2
$$

> [!THEOREM]
> Every consistent update set converges to the same document.

- [x] Offline edits merge on reconnect
- [x] Presence cursors broadcast to the room

\`\`\`python
def residual(xs):
    return sum(x * x for x in xs)
\`\`\`
`;

function download(name: string, content: string, type: string): void {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = name;
  anchor.click();
  URL.revokeObjectURL(url);
}

export default function Page() {
  const [room, setRoom] = useState("demo-room");
  const [roomInput, setRoomInput] = useState("demo-room");
  const [token, setToken] = useState("");
  const [name, setName] = useState("Ada");
  const [text, setText] = useState("");
  const [status, setStatus] = useState<ConnectionStatus>("connecting");
  const [presence, setPresence] = useState<PresenceUser[]>([]);
  const [snapshots, setSnapshots] = useState<Snapshot[]>([]);
  const [latestVersion, setLatestVersion] = useState(0);
  const [notice, setNotice] = useState("");
  const [maxEditBytes, setMaxEditBytes] = useState(() => {
    if (typeof window === "undefined") return 200_000;
    try {
      return resolveInitialLimit(window.localStorage.getItem("crdt-max-frame-bytes"));
    } catch {
      return 200_000;
    }
  });
  const [recoveryRequired, setRecoveryRequired] = useState(false);
  const [recoveryError, setRecoveryError] = useState("");
  const [historyOpen, setHistoryOpen] = useState(false);

  const docRef = useRef<Y.Doc | null>(null);
  const ytextRef = useRef<Y.Text | null>(null);
  const persistenceRef = useRef<{ destroy: () => void } | null>(null);
  const providerRef = useRef<RoomProvider | null>(null);
  const textRef = useRef("");

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const requested = params.get("room") ?? "demo-room";
    setRoom(requested);
    setRoomInput(requested);
  }, []);

  useEffect(() => {
    let cancelled = false;
    textRef.current = "";
    setText("");
    setPresence([]);
    setRecoveryRequired(false);
    const doc = new Y.Doc();
    const ytext = doc.getText("content");
    docRef.current = doc;
    ytextRef.current = ytext;
    let persistence: { destroy: () => void; whenSynced?: Promise<unknown> } | null = null;

    const observer = () => {
      const next = ytext.toString();
      textRef.current = next;
      setText(next);
    };
    ytext.observe(observer);

    void (async () => {
      try {
        const { IndexeddbPersistence } = await import("y-indexeddb");
        if (cancelled) return;
        const store = new IndexeddbPersistence(`crdt-scratchpad-${room}`, doc);
        persistence = store as unknown as { destroy: () => void; whenSynced?: Promise<unknown> };
        persistenceRef.current = persistence;
        await store.whenSynced;
        if (!cancelled) observer();
      } catch {
        if (!cancelled) setNotice("IndexedDB is unavailable; edits stay in memory for this tab.");
      }
    })();

    const provider = new RoomProvider(doc, {
      roomId: room,
      token,
      user: { name, color: colorFor(name) },
      onStatus: setStatus,
      onPresence: setPresence,
      onError: (message) => setNotice(message),
      onLimits: (limits) => {
        setMaxEditBytes(limits.maxFrameBytes);
        try {
          window.localStorage.setItem("crdt-max-frame-bytes", String(limits.maxFrameBytes));
        } catch {
          /* storage may be blocked; the in-memory limit still applies */
        }
      },
      onRecoveryRequired: () => setRecoveryRequired(true),
    });
    providerRef.current = provider;
    provider.connect();

    return () => {
      cancelled = true;
      ytext.unobserve(observer);
      provider.destroy();
      persistence?.destroy();
      persistenceRef.current = null;
      doc.destroy();
      docRef.current = null;
      ytextRef.current = null;
      providerRef.current = null;
    };
  }, [room, token, name]);

  const refreshSnapshots = useCallback(async () => {
    try {
      const result = await listSnapshots(room, token);
      setSnapshots(result.items);
      setLatestVersion(result.latest_version);
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "could not load snapshots");
    }
  }, [room, token]);

  useEffect(() => {
    void refreshSnapshots();
  }, [refreshSnapshots]);

  const guardEdit = (inserted: string, removed = 0): boolean => {
    if (!exceedsByteLimit(inserted, maxEditBytes, removed)) return true;
    setNotice(`This edit is ${new TextEncoder().encode(inserted).length} bytes; the relay accepts at most ${maxEditBytes}. Split large pastes into smaller edits.`);
    return false;
  };

  const onChange = (event: React.ChangeEvent<HTMLTextAreaElement>) => {
    const next = event.target.value;
    const ytext = ytextRef.current;
    if (!ytext) return;
    const splice = singleSplice(ytext.toString(), next);
    if (!guardEdit(splice.inserted, splice.removed)) return;
    docRef.current?.transact(() => applySplice(ytext, splice));
    textRef.current = next;
    setText(next);
  };

  const onSelect = (event: React.SyntheticEvent<HTMLTextAreaElement>) => {
    const element = event.currentTarget;
    providerRef.current?.setCursor(element.selectionStart, element.selectionEnd);
  };

  const onCheckpoint = async () => {
    try {
      const result = await checkpoint(room, token, "manual checkpoint");
      setNotice(result.created ? `Saved snapshot v${result.snapshot.version}` : "No new changes to snapshot");
      await refreshSnapshots();
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "checkpoint failed");
    }
  };

  const onRestore = async (version: number) => {
    try {
      const detail = await restoreSnapshot(room, version, token);
      const updates = decodeSnapshotPayload(base64ToBytes(detail.payload_b64));
      const restored = new Y.Doc();
      for (const update of updates) Y.applyUpdate(restored, update);
      const target = restored.getText("content").toString();
      restored.destroy();
      const ytext = ytextRef.current;
      if (ytext && docRef.current) {
        const splice = singleSplice(textRef.current, target);
        if (!guardEdit(splice.inserted, splice.removed)) return;
        docRef.current.transact(() => applySplice(ytext, splice));
        textRef.current = target;
        setText(target);
      }
      setNotice(`Restored version v${version} as a new edit`);
      await refreshSnapshots();
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "restore failed");
    }
  };

  const insertTemplate = () => {
    const ytext = ytextRef.current;
    if (!ytext || !docRef.current) return;
    const next = textRef.current.trim().length === 0 ? TEMPLATE : `${textRef.current}\n\n${TEMPLATE}`;
    const splice = singleSplice(textRef.current, next);
    if (!guardEdit(splice.inserted)) return;
    docRef.current.transact(() => applySplice(ytext, splice));
    textRef.current = next;
    setText(next);
  };

  const preview = useMemo(() => renderMarkdown(text), [text]);
  const wordCount = useMemo(() => text.trim().split(/\s+/).filter(Boolean).length, [text]);

  return (
    <main className="shell">
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark">∫</span>
          <div>
            <strong>CRDT Scratchpad</strong>
            <span className="brand-sub">Markdown + LaTeX, local-first</span>
          </div>
        </div>
        <form
          className="room-form"
          onSubmit={(event) => {
            event.preventDefault();
            const next = roomInput.trim();
            if (!next) return;
            window.history.replaceState(null, "", `?room=${encodeURIComponent(next)}`);
            setRoom(next);
          }}
        >
          <label className="sr-only" htmlFor="room">Room</label>
          <input id="room" value={roomInput} onChange={(event) => setRoomInput(event.target.value)} placeholder="room-id" />
          <label className="sr-only" htmlFor="name">Display name</label>
          <input id="name" value={name} onChange={(event) => setName(event.target.value)} placeholder="your name" />
          <label className="sr-only" htmlFor="token">Room token</label>
          <input id="token" type="password" value={token} onChange={(event) => setToken(event.target.value)} placeholder="room token" />
          <button type="submit">Join</button>
        </form>
        <div className={`status status-${status}`} role="status">
          <span className="dot" /> {status}
        </div>
      </header>

      <section className="meta">
        <div className="presence" aria-label="Active collaborators">
          {presence.length === 0 ? (
            <span className="muted">No peers yet</span>
          ) : (
            presence.map((user) => (
              <span key={user.clientId} className="avatar" style={{ background: user.color }} title={user.name}>
                {user.name.slice(0, 1).toUpperCase()}
              </span>
            ))
          )}
          <span className="muted">{presence.length} collaborator{presence.length === 1 ? "" : "s"}</span>
        </div>
        <div className="actions">
          <button type="button" onClick={insertTemplate} disabled={recoveryRequired}>Insert template</button>
          <button type="button" onClick={onCheckpoint}>Checkpoint</button>
          <button type="button" onClick={() => setHistoryOpen((open) => !open)}>
            History ({snapshots.length})
          </button>
          <button type="button" onClick={() => download(`${room}.md`, exportMarkdown(text), "text/markdown")}>
            Export .md
          </button>
          <button type="button" onClick={() => download(`${room}.tex`, exportLatex(text), "application/x-tex")}>
            Export .tex
          </button>
        </div>
      </section>

      {recoveryRequired ? (
        <div className="notice" role="alert">
          Local edits exceed the server's frame limit and cannot be synced.{" "}
          <button
            type="button"
            className="link"
            onClick={() => {
              setRecoveryError("");
              providerRef.current?.destroy();
              providerRef.current = null;
              persistenceRef.current?.destroy();
              persistenceRef.current = null;
              docRef.current?.destroy();
              docRef.current = null;
              const request = indexedDB.deleteDatabase(`crdt-scratchpad-${room}`);
              request.onsuccess = () => window.location.reload();
              request.onerror = () => setRecoveryError("Could not delete the local cache. Check browser storage.");
              request.onblocked = () =>
                setRecoveryError("Close other tabs of this app, then retry the cache reset.");
            }}
          >
            Clear local cache and resync
          </button>
          {recoveryError ? <p className="error">{recoveryError}</p> : null}
        </div>
      ) : null}

      {notice ? (
        <div className="notice" role="status">
          {notice}
          <button type="button" className="link" onClick={() => setNotice("")}>dismiss</button>
        </div>
      ) : null}

      <section className="workspace">
        <div className="pane">
          <div className="pane-head">
            <span>Source</span>
            <span className="muted">{wordCount} words</span>
          </div>
          <textarea
            className="editor"
            value={text}
            onChange={onChange}
            onSelect={onSelect}
            onKeyUp={onSelect}
            spellCheck={false}
            disabled={recoveryRequired}
            placeholder={recoveryRequired ? "Clear the local cache to continue." : "Start typing Markdown with $inline$ and $$display$$ math..."}
            aria-label="Markdown source"
          />
        </div>
        <div className="pane">
          <div className="pane-head">
            <span>Preview</span>
            <span className="muted">KaTeX</span>
          </div>
          <article className="preview" dangerouslySetInnerHTML={{ __html: preview }} />
        </div>
      </section>

      {historyOpen ? (
        <aside className="drawer" aria-label="Snapshot history">
          <div className="drawer-head">
            <strong>Snapshot history</strong>
            <button type="button" className="link" onClick={() => setHistoryOpen(false)}>close</button>
          </div>
          {snapshots.length === 0 ? (
            <p className="muted">No checkpoints yet. Edits checkpoint automatically after a quiet period.</p>
          ) : (
            <ul>
              {snapshots.map((snapshot) => (
                <li key={snapshot.version}>
                  <div>
                    <strong>v{snapshot.version}</strong>
                    {snapshot.version === latestVersion ? <span className="badge">latest</span> : null}
                    <div className="muted">
                      {new Date(snapshot.created_at).toLocaleString()} · {snapshot.size_bytes} B · {snapshot.update_count} updates
                    </div>
                    {snapshot.label ? <div className="muted">{snapshot.label}</div> : null}
                  </div>
                  <button
                    type="button"
                    onClick={() => void onRestore(snapshot.version)}
                    disabled={recoveryRequired}
                  >
                    Restore
                  </button>
                </li>
              ))}
            </ul>
          )}
        </aside>
      ) : null}
    </main>
  );
}
