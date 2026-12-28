import { concatByteParts as concatBytes } from "../lib/bytes.js";
import { documentCounts } from "../app/documents/store.js";
import { activeShardSetRecord } from "../app/shard_store.js";
import { createTestDocument, createTestShardSet } from "./protocol_test_data.mjs";
import assert from "node:assert/strict";
import test from "node:test";
import { gzipSync } from "node:zlib";

import { sha256 } from "@noble/hashes/sha2.js";

import { extractFiles } from "../app/backup_document.js";
import {
  DOCUMENT_MAGIC,
  LEGACY_BACKUP_DOCUMENT_VERSION,
  FRAME_MAGIC,
  FRAME_TYPE_AUTH,
  FRAME_TYPE_KEY,
  FRAME_TYPE_MAIN,
  FRAME_VERSION,
  MAX_FALLBACK_LINES,
  MAX_FALLBACK_NORMALIZED_CHARS,
  SHARD_KEY_PASSPHRASE,
  SHARD_KEY_SIGNING_SEED,
} from "../app/constants.js";
import { parsePages } from "../app/frames_parse.js";
import { decodeShardPayload } from "../app/frames_protocol.js";
import { autoRecoverShardSecret } from "../app/shards.js";
import { createInitialState } from "../app/state/initial.js";
import { encodeCbor } from "../lib/cbor.js";
import { crc32 } from "../lib/crc32.js";
import { decodePayloadString, readUvarint } from "../lib/encoding.js";
import { makeZip } from "../lib/zip.js";

if (typeof globalThis.atob !== "function") {
  globalThis.atob = (value) => Buffer.from(value, "base64").toString("binary");
}

function encodeUvarint(value) {
  let current = BigInt(value);
  const out = [];
  while (true) {
    const byte = Number(current & 0x7fn);
    current >>= 7n;
    if (current) {
      out.push(byte | 0x80);
    } else {
      out.push(byte);
      break;
    }
  }
  return Uint8Array.from(out);
}

function toUnpaddedBase64(bytes) {
  return Buffer.from(bytes).toString("base64").replace(/=+$/u, "");
}

function buildBackupDocument(manifest, payload) {
  const manifestBytes = encodeCbor(manifest);
  return concatBytes([
    Uint8Array.from(DOCUMENT_MAGIC),
    encodeUvarint(LEGACY_BACKUP_DOCUMENT_VERSION),
    encodeUvarint(manifestBytes.length),
    manifestBytes,
    encodeUvarint(payload.length),
    payload,
  ]);
}

function buildFrame({
  frameType,
  data,
  index = 0,
  total = 1,
  docId = Uint8Array.of(1, 2, 3, 4, 5, 6, 7, 8),
}) {
  const body = concatBytes([
    Uint8Array.from(FRAME_MAGIC),
    encodeUvarint(FRAME_VERSION),
    Uint8Array.of(frameType),
    docId,
    encodeUvarint(index),
    encodeUvarint(total),
    encodeUvarint(data.length),
    data,
  ]);
  const crc = crc32(body);
  return concatBytes([
    body,
    Uint8Array.of((crc >>> 24) & 0xff, (crc >>> 16) & 0xff, (crc >>> 8) & 0xff, crc & 0xff),
  ]);
}

function shardPayload(overrides = {}) {
  return {
    version: 1,
    type: SHARD_KEY_PASSPHRASE,
    threshold: 2,
    share_count: 3,
    share_index: 1,
    length: 1,
    share: new Uint8Array(16),
    hash: new Uint8Array(32),
    pub: new Uint8Array(32),
    sig: new Uint8Array(64),
    ...overrides,
  };
}

function overlongVersionMap(deterministicBytes) {
  const marker = Uint8Array.of(0x67, 0x76, 0x65, 0x72, 0x73, 0x69, 0x6f, 0x6e, 0x01);
  for (let idx = 0; idx <= deterministicBytes.length - marker.length; idx += 1) {
    let matches = true;
    for (let subIdx = 0; subIdx < marker.length; subIdx += 1) {
      if (deterministicBytes[idx + subIdx] !== marker[subIdx]) {
        matches = false;
        break;
      }
    }
    if (!matches) continue;
    const out = new Uint8Array(deterministicBytes.length + 1);
    out.set(deterministicBytes.slice(0, idx + marker.length - 1), 0);
    out[idx + marker.length - 1] = 0x18;
    out[idx + marker.length] = 0x01;
    out.set(deterministicBytes.slice(idx + marker.length), idx + marker.length + 1);
    return out;
  }
  throw new Error("unable to locate encoded version marker");
}

function buildDirectManifestEntries(files) {
  return files.map((file) => [file.path, file.data.length, sha256(file.data), null]);
}

test("extractFiles supports stable-v1 direct manifest entries", async () => {
  const files = [
    { path: "docs/a.txt", data: new Uint8Array([1, 2, 3]) },
    { path: "docs/b.txt", data: new Uint8Array([4, 5]) },
  ];
  const payload = concatBytes(files.map((file) => file.data));
  const manifest = {
    version: 1,
    created: 1_700_000_000,
    sealed: true,
    seed: null,
    input_origin: "file",
    input_roots: [],
    payload_codec: "raw",
    path_encoding: "direct",
    files: buildDirectManifestEntries(files),
  };

  const extracted = await extractFiles(buildBackupDocument(manifest, payload));
  assert.equal(extracted.files.length, 2);
  assert.equal(extracted.files[0].path, "docs/a.txt");
  assert.deepEqual(Array.from(extracted.files[0].data), [1, 2, 3]);
  assert.equal(extracted.files[1].path, "docs/b.txt");
  assert.deepEqual(Array.from(extracted.files[1].data), [4, 5]);
});

test("extractFiles supports stable-v1 prefix_table manifest entries", async () => {
  const aData = new Uint8Array([10, 11, 12]);
  const bData = new Uint8Array([13]);
  const manifest = {
    version: 1,
    created: 1_700_000_000,
    sealed: true,
    seed: null,
    input_origin: "directory",
    input_roots: ["docs"],
    payload_codec: "raw",
    path_encoding: "prefix_table",
    path_prefixes: ["", "docs", "docs/sub"],
    files: [
      [1, "a.txt", aData.length, sha256(aData), null],
      [2, "b.txt", bData.length, sha256(bData), null],
    ],
  };
  const payload = concatBytes([aData, bData]);

  const extracted = await extractFiles(buildBackupDocument(manifest, payload));
  assert.deepEqual(
    extracted.files.map((file) => file.path),
    ["docs/a.txt", "docs/sub/b.txt"],
  );
});

test("extractFiles rejects gzip payloads with trailing members", async () => {
  const data = new Uint8Array([1, 2, 3]);
  const manifest = {
    version: 1,
    created: 1_700_000_000,
    sealed: true,
    seed: null,
    input_origin: "file",
    input_roots: [],
    payload_codec: "gzip",
    payload_raw_len: data.length,
    path_encoding: "direct",
    files: buildDirectManifestEntries([{ path: "a.txt", data }]),
  };
  const payload = concatBytes([gzipSync(data), gzipSync(new Uint8Array())]);

  await assert.rejects(
    () => extractFiles(buildBackupDocument(manifest, payload)),
    /invalid gzip payload/,
  );
});

test("extractFiles rejects legacy map-style file entries", async () => {
  const data = new Uint8Array([7]);
  const manifest = {
    version: 1,
    created: 1_700_000_000,
    sealed: true,
    seed: null,
    input_origin: "file",
    input_roots: [],
    payload_codec: "raw",
    path_encoding: "direct",
    files: [{ path: "a.txt", size: 1, hash: sha256(data), mtime: null }],
  };
  const document = buildBackupDocument(manifest, data);
  await assert.rejects(() => extractFiles(document), /array encoding/);
});

test("extractFiles rejects nondeterministic manifest CBOR", async () => {
  const nondeterministicManifest = Uint8Array.of(0x18, 0x01);
  const document = concatBytes([
    Uint8Array.from(DOCUMENT_MAGIC),
    encodeUvarint(LEGACY_BACKUP_DOCUMENT_VERSION),
    encodeUvarint(nondeterministicManifest.length),
    nondeterministicManifest,
    encodeUvarint(0),
  ]);
  await assert.rejects(() => extractFiles(document), /deterministic CBOR encoding/);
});

test("readUvarint rejects overlong encodings", () => {
  assert.throws(() => readUvarint(Uint8Array.of(0x80, 0x00), 0), /overlong varint/);
});

test("decodePayloadString accepts only strict unpadded base64", () => {
  assert.equal(decodePayloadString("YQ=="), null);
  assert.equal(decodePayloadString("YWJjZA-_"), null);
  assert.equal(decodePayloadString("AB"), null);
  const decoded = decodePayloadString("YQ");
  assert.ok(decoded instanceof Uint8Array);
  assert.deepEqual(Array.from(decoded), [97]);
});

test("parsePages rejects frames above MAX_MAIN_FRAME_TOTAL", () => {
  const state = createInitialState();
  const frame = buildFrame({ frameType: FRAME_TYPE_MAIN, data: Uint8Array.of(1), total: 5_000 });
  const payload = toUnpaddedBase64(frame);
  assert.throws(
    () => parsePages(state, payload),
    /input is neither valid QR payloads nor valid fallback text/,
  );
});

test("parsePages rejects nondeterministic AUTH CBOR payload", () => {
  const authPayload = {
    version: 1,
    hash: new Uint8Array(32),
    pub: new Uint8Array(32),
    sig: new Uint8Array(64),
  };
  const overlongEncoding = overlongVersionMap(encodeCbor(authPayload));
  const frame = buildFrame({ frameType: FRAME_TYPE_AUTH, data: overlongEncoding });
  const state = createInitialState();

  const added = parsePages(state, toUnpaddedBase64(frame));
  assert.equal(added, 0);
  assert.equal(documentCounts(state).authErrors, 1);
  assert.equal(Array.from(state.documents.values())[0].authPayload, null);
});

test("parsePages counts an invalid shard payload as an error and stores no sheet", () => {
  for (const [name, payload, message] of [
    [
      "share of 15 bytes",
      encodeCbor(shardPayload({ length: 15, share: new Uint8Array(15) })),
      "shard share length must be a multiple of block size",
    ],
    [
      "256 shares",
      encodeCbor(shardPayload({ share_count: 256 })),
      "shard share_count must be <= 255",
    ],
    [
      "signing seed of 31 bytes",
      encodeCbor(
        shardPayload({ type: SHARD_KEY_SIGNING_SEED, length: 31, share: new Uint8Array(32) }),
      ),
      "signing-seed shard length must be 32",
    ],
    [
      "nondeterministic CBOR",
      overlongVersionMap(encodeCbor(shardPayload())),
      "shard payload must use deterministic CBOR encoding (indefinite-length items are not allowed)",
    ],
  ]) {
    assert.throws(() => decodeShardPayload(payload), { message }, name);

    const state = createInitialState();
    const frame = buildFrame({ frameType: FRAME_TYPE_KEY, data: payload });
    assert.equal(parsePages(state, toUnpaddedBase64(frame)), 0, name);
    assert.equal(state.shardErrors, 1, name);
    assert.equal(activeShardSetRecord(state)?.shardFrames.size ?? 0, 0, name);
  }
});

test("parsePages rejects typed text above the line and character limits", () => {
  const line = "y".repeat(41);
  for (const [heading, lines, message] of [
    [
      "MAIN FRAME",
      new Array(MAX_FALLBACK_LINES + 1).fill("yy"),
      /fallback exceeds MAX_FALLBACK_LINES/,
    ],
    [
      "SHARD FRAME",
      new Array(Math.ceil((MAX_FALLBACK_NORMALIZED_CHARS + 1) / line.length)).fill(line),
      /fallback exceeds MAX_FALLBACK_NORMALIZED_CHARS/,
    ],
  ]) {
    const text = [heading, ...lines].join("\n");
    const row = `${heading}: ${message.source}`;
    assert.throws(() => parsePages(createInitialState(), text), message, row);
  }
});

test("parsePages rejects structurally invalid shard payload share lengths", () => {
  const shardPayload = {
    version: 1,
    type: SHARD_KEY_PASSPHRASE,
    threshold: 2,
    share_count: 3,
    share_index: 1,
    length: 15,
    share: new Uint8Array(15),
    hash: new Uint8Array(32),
    pub: new Uint8Array(32),
    sig: new Uint8Array(64),
  };
  const frame = buildFrame({ frameType: FRAME_TYPE_KEY, data: encodeCbor(shardPayload) });
  const state = createInitialState();

  const added = parsePages(state, toUnpaddedBase64(frame));
  assert.equal(added, 0);
  assert.equal(state.shardErrors, 1);
  assert.equal(activeShardSetRecord(state)?.shardFrames.size ?? 0, 0);
});

test("parsePages rejects shard payloads above MAX_SHARD_SHARES", () => {
  const shardPayload = {
    version: 1,
    type: SHARD_KEY_PASSPHRASE,
    threshold: 2,
    share_count: 256,
    share_index: 1,
    length: 1,
    share: new Uint8Array(16),
    hash: new Uint8Array(32),
    pub: new Uint8Array(32),
    sig: new Uint8Array(64),
  };
  const frame = buildFrame({ frameType: FRAME_TYPE_KEY, data: encodeCbor(shardPayload) });
  const state = createInitialState();

  const added = parsePages(state, toUnpaddedBase64(frame));
  assert.equal(added, 0);
  assert.equal(state.shardErrors, 1);
  assert.equal(activeShardSetRecord(state)?.shardFrames.size ?? 0, 0);
});

test("parsePages rejects non-32-byte signing-seed shard payloads", () => {
  const shardPayload = {
    version: 1,
    type: SHARD_KEY_SIGNING_SEED,
    threshold: 2,
    share_count: 3,
    share_index: 1,
    length: 31,
    share: new Uint8Array(32),
    hash: new Uint8Array(32),
    pub: new Uint8Array(32),
    sig: new Uint8Array(64),
  };
  const frame = buildFrame({ frameType: FRAME_TYPE_KEY, data: encodeCbor(shardPayload) });
  const state = createInitialState();

  const added = parsePages(state, toUnpaddedBase64(frame));
  assert.equal(added, 0);
  assert.equal(state.shardErrors, 1);
  assert.equal(activeShardSetRecord(state)?.shardFrames.size ?? 0, 0);
});

test("parsePages rejects nondeterministic shard CBOR payload", () => {
  const shardPayload = {
    version: 1,
    type: SHARD_KEY_PASSPHRASE,
    threshold: 2,
    share_count: 3,
    share_index: 1,
    length: 1,
    share: new Uint8Array(16),
    hash: new Uint8Array(32),
    pub: new Uint8Array(32),
    sig: new Uint8Array(64),
  };
  const overlongEncoding = overlongVersionMap(encodeCbor(shardPayload));
  const frame = buildFrame({ frameType: FRAME_TYPE_KEY, data: overlongEncoding });
  const state = createInitialState();

  const added = parsePages(state, toUnpaddedBase64(frame));
  assert.equal(added, 0);
  assert.equal(state.shardErrors, 1);
  assert.equal(activeShardSetRecord(state)?.shardFrames.size ?? 0, 0);
});

test("parsePages rejects fallback input above MAX_FALLBACK_LINES", () => {
  const state = createInitialState();
  const fallbackLines = Array.from({ length: MAX_FALLBACK_LINES + 1 }, () => "yy");
  const text = `MAIN FRAME\n${fallbackLines.join("\n")}`;
  assert.throws(() => parsePages(state, text), /fallback exceeds MAX_FALLBACK_LINES/);
});

test("parsePages rejects fallback input above MAX_FALLBACK_NORMALIZED_CHARS", () => {
  const state = createInitialState();
  const line = "y".repeat(41);
  const lineCount = Math.ceil((MAX_FALLBACK_NORMALIZED_CHARS + 1) / line.length);
  const fallbackLines = Array.from({ length: lineCount }, () => line);
  const text = `SHARD FRAME\n${fallbackLines.join("\n")}`;
  assert.throws(() => parsePages(state, text), /fallback exceeds MAX_FALLBACK_NORMALIZED_CHARS/);
});

test("autoRecoverShardSecret rejects shard/doc hash mismatch before reconstruction", () => {
  const state = createInitialState();
  const document = createTestDocument(state, Uint8Array.of(9, 8, 7));
  const shards = createTestShardSet(state);
  document.total = 1;
  document.mainFrames.set(0, { data: Uint8Array.of(9, 8, 7) });
  shards.threshold = 1;
  shards.docHashHex = "00".repeat(32);
  shards.shardFrames.set(1, {
    version: 1,
    keyType: SHARD_KEY_PASSPHRASE,
    threshold: 1,
    shareCount: 1,
    shareIndex: 1,
    secretLen: 1,
    share: new Uint8Array(16),
    docHash: new Uint8Array(32),
    signPub: new Uint8Array(32),
    signature: new Uint8Array(64),
  });

  const recovered = autoRecoverShardSecret(state);
  assert.equal(recovered, false);
  assert.equal(state.recoveredShardSecret, "");
  assert.equal(state.shardStatus.type, "error");
  assert.match(state.shardStatus.lines.join("\n"), /do not match the added backup/);
});

test("makeZip rejects unsafe traversal paths", () => {
  assert.throws(
    () => makeZip([{ path: "../escape.txt", data: Uint8Array.of(1, 2, 3) }]),
    /must not contain '\.' or '\.\.'/,
  );
});
