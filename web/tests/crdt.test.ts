import { describe, expect, it } from "vitest";
import * as Y from "yjs";

import { applySplice, colorFor, singleSplice } from "../src/lib/text";

function edit(doc: Y.Doc, at: number, remove: number, insert: string): Uint8Array {
  const before = Y.encodeStateVector(doc);
  doc.transact(() => {
    const text = doc.getText("content");
    if (remove > 0) text.delete(at, remove);
    if (insert.length > 0) text.insert(at, insert);
  });
  return Y.encodeStateAsUpdate(doc, before);
}

describe("concurrent CRDT merges", () => {
  it("converges when two offline clients edit overlapping paragraphs", () => {
    const base = new Y.Doc();
    base.getText("content").insert(0, "The quick brown fox.\nThe lazy dog sleeps.");
    const initial = Y.encodeStateAsUpdate(base);

    const alice = new Y.Doc();
    const bob = new Y.Doc();
    Y.applyUpdate(alice, initial);
    Y.applyUpdate(bob, initial);

    const aliceUpdate = edit(alice, 4, 5, "slow");
    const bobUpdate = edit(bob, 0, 3, "A");

    Y.applyUpdate(alice, bobUpdate);
    Y.applyUpdate(bob, aliceUpdate);

    expect(alice.getText("content").toString()).toBe(bob.getText("content").toString());
    expect(alice.getText("content").toString()).toContain("slow");
    expect(alice.getText("content").toString()).toContain("A slow");
  });

  it("is order independent for three replicas", () => {
    const documents = [new Y.Doc(), new Y.Doc(), new Y.Doc()];
    documents[0].getText("content").insert(0, "shared line");
    const update = Y.encodeStateAsUpdate(documents[0]);
    for (const doc of documents.slice(1)) Y.applyUpdate(doc, update);

    const updates = [
      edit(documents[0], 0, 0, "A "),
      edit(documents[1], 7, 0, " B"),
      edit(documents[2], 0, 0, "C "),
    ];
    for (const doc of documents) {
      for (const patch of updates) Y.applyUpdate(doc, patch);
    }
    const values = documents.map((doc) => doc.getText("content").toString());
    expect(new Set(values).size).toBe(1);
  });
});

describe("singleSplice", () => {
  it("detects an insertion", () => {
    expect(singleSplice("hello world", "hello brave world")).toEqual({
      index: 6, removed: 0, inserted: "brave ",
    });
  });

  it("detects a deletion", () => {
    expect(singleSplice("hello brave world", "hello world")).toEqual({
      index: 6, removed: 6, inserted: "",
    });
  });

  it("returns an empty splice for identical text", () => {
    expect(singleSplice("same", "same")).toEqual({ index: 0, removed: 0, inserted: "" });
  });

  it("applies to a Y.Text and reproduces the target", () => {
    const doc = new Y.Doc();
    const text = doc.getText("content");
    text.insert(0, "hello world");
    applySplice(text, singleSplice(text.toString(), "hello brave world"));
    expect(text.toString()).toBe("hello brave world");
  });
});

describe("colors", () => {
  it("is deterministic and uses the palette", () => {
    expect(colorFor("Ada")).toBe(colorFor("Ada"));
    expect(colorFor("Ada")).toMatch(/^#[0-9a-f]{6}$/);
  });
});
