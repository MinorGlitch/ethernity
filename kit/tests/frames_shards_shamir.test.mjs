import { documentCounts } from "../app/documents/store.js";
import { activeShardSetRecord, shardCounts, cloneShardPayload } from "../app/shard_store.js";
import {
  signAuthPayload,
  createTestDocument,
  createTestShardSet,
  buildFrame,
  concatBytes,
  encodeZBase32,
  ensureAtob,
  mutateFrameCrc,
  toUnpaddedBase64,
  primaryDocumentRecord,
} from "./protocol_test_data.mjs";
import assert from "node:assert/strict";
import test from "node:test";

import {
  AUTH_VERSION,
  FRAME_TYPE_AUTH,
  FRAME_TYPE_KEY,
  FRAME_TYPE_MAIN,
  LEGACY_SHARD_VERSION,
  MAX_CIPHERTEXT_BYTES,
  MAX_QR_PAYLOAD_CHARS,
  SHARD_DOMAIN,
  SHARD_KEY_PASSPHRASE,
  SHARD_KEY_SIGNING_SEED,
  SHARD_VERSION,
  textEncoder,
} from "../app/constants.js";
import { updateAuthStatus } from "../app/auth.js";
import { detectSection, parsePages, parseScannedPage } from "../app/frames_parse.js";
import { decodeFrame, decodeShardPayload } from "../app/frames_protocol.js";
import { verifyCollectedShardSignatures } from "../app/shard_auth.js";
import { listMissing } from "../app/frame_list.js";
import {
  ensureDocumentCiphertextAndHash,
  reassembleCiphertext,
  syncCollectedCiphertext,
} from "../app/frames_cipher.js";
import { autoRecoverShardSecret } from "../app/shards.js";
import { createInitialState } from "../app/state/initial.js";
import { encodeCbor } from "../lib/cbor.js";
import { blake2b256 } from "../lib/blake2b.js";
import { bytesToHex, hexToBytes } from "../lib/bytes.js";
import { getSigningPublicKey, signSigningMessage } from "../lib/ed25519.js";
import { recoverSecretFromShards } from "../lib/shamir.js";

ensureAtob();

const FIXTURE_PASSPHRASE = "stable-v1-shamir-meaningful";
const FIXTURE_SHARES = {
  docHashHex: "61edf49ad177241230eed9b9ce9279a4a3c2f4ecf4258a0de53f041a134f3ce4",
  share1: "e7fdbe85696bbbe4b866e834b96163685ef63664d9ea8746f942799aef313b11",
  share2: "5a67deac6678005323ba45d1d1757dc1ca5bc36a016ebc24581b4735de627622",
  share3: "ceee014b637696c1aaf1de8d097977dbb9c0906fb6ed5505c72c52af31534d33",
};
const PYTHON_V2_SHARD_PAYLOAD_B64 =
  "q2NwdWJYINBKsjJ0K7SrOhNovUYV5ObQIkq3GgFrr4UgozLJd4c3Y3NpZ1hAWEsoTiqBNQb1DQfDrPstJfpOx3jJSN6LP/6YcgXY7OgAqttX4s1XA7c/DNsSsZbcuOzWEzdcZtLDYK22blOXAmRoYXNoWCBh7fSa0XckEjDu2bnOknmko8L07PQlig3lPwQaE0885GR0eXBlanBhc3NwaHJhc2Vlc2hhcmVYIOf9voVpa7vkuGboNLlhY2he9jZk2eqHRvlCeZrvMTsRZmxlbmd0aBgbZnNldF9pZFAAESIzRFVmd4iZqrvM3e7/Z3ZlcnNpb24CaXRocmVzaG9sZAJrc2hhcmVfY291bnQDa3NoYXJlX2luZGV4AQ==";
const PYTHON_V2_SHARD_SET_ID_HEX = "00112233445566778899aabbccddeeff";
const AUTH_SEED = new Uint8Array(32).fill(0x42);
const AUTH_SIGN_PUB = getSigningPublicKey(AUTH_SEED);

function shardPayload({
  version = LEGACY_SHARD_VERSION,
  keyType = SHARD_KEY_PASSPHRASE,
  threshold = 2,
  shareCount = 3,
  shareIndex = 1,
  secretLen = FIXTURE_PASSPHRASE.length,
  shareHex = FIXTURE_SHARES.share1,
  docHash = hexToBytes(FIXTURE_SHARES.docHashHex),
  signPub = new Uint8Array(32),
  signature = new Uint8Array(64),
  shardSetId = null,
}) {
  const payload = {
    version,
    type: keyType,
    threshold,
    share_count: shareCount,
    share_index: shareIndex,
    length: secretLen,
    share: hexToBytes(shareHex),
    hash: docHash,
    pub: signPub,
    sig: signature,
  };
  if (shardSetId) {
    payload.set_id = shardSetId;
  }
  return payload;
}

function addAuthenticatedDocument(state, ciphertext, signPub = AUTH_SIGN_PUB) {
  const docHash = blake2b256(ciphertext);
  const docId = docHash.slice(0, 8);
  parseScannedPage(state, {
    bytes: buildFrame({
      frameType: FRAME_TYPE_MAIN,
      docId,
      data: ciphertext,
    }),
  });
  parseScannedPage(state, {
    bytes: buildFrame({
      frameType: FRAME_TYPE_AUTH,
      docId,
      data: encodeCbor({
        version: 1,
        hash: docHash,
        pub: signPub,
        sig: signAuthPayload(docHash, signPub, AUTH_SEED),
      }),
    }),
  });
  return { docHash, docId };
}

function bytesFromBase64(value) {
  return Uint8Array.from(Buffer.from(value, "base64"));
}

test("parsePages handles frame state transitions and hash caching", () => {
  const state = createInitialState();
  const docId = blake2b256(Uint8Array.of(1, 2, 6)).slice(0, 8);

  const main0 = toUnpaddedBase64(
    buildFrame({
      frameType: FRAME_TYPE_MAIN,
      data: Uint8Array.of(1, 2),
      index: 0,
      total: 2,
      docId,
    }),
  );
  const main0Dup = toUnpaddedBase64(
    buildFrame({
      frameType: FRAME_TYPE_MAIN,
      data: Uint8Array.of(1, 2),
      index: 0,
      total: 2,
      docId,
    }),
  );
  const main0Conflict = toUnpaddedBase64(
    buildFrame({
      frameType: FRAME_TYPE_MAIN,
      data: Uint8Array.of(3, 4),
      index: 0,
      total: 2,
      docId,
    }),
  );
  const foreignDoc = toUnpaddedBase64(
    buildFrame({
      frameType: FRAME_TYPE_MAIN,
      data: Uint8Array.of(5),
      index: 1,
      total: 2,
      docId: Uint8Array.of(1, 1, 1, 1, 1, 1, 1, 1),
    }),
  );
  const keyFrame = toUnpaddedBase64(
    buildFrame({
      frameType: FRAME_TYPE_KEY,
      data: encodeCbor(
        shardPayload({ threshold: 1, shareCount: 1, secretLen: 1, shareHex: "00".repeat(16) }),
      ),
      docId,
    }),
  );

  assert.equal(parsePages(state, main0), 1);
  assert.equal(parsePages(state, main0Dup), 0);
  assert.equal(parsePages(state, main0Conflict), 0);
  assert.equal(parsePages(state, foreignDoc), 1);
  assert.equal(parsePages(state, keyFrame), 1);

  assert.equal(documentCounts(state).duplicates, 1);
  assert.equal(documentCounts(state).conflicts, 1);
  assert.equal(state.shardSets.size, 1);
  assert.equal(state.documents.size, 2);
  assert.deepEqual(
    listMissing(primaryDocumentRecord(state).total, primaryDocumentRecord(state).mainFrames),
    [1],
  );

  const main1 = toUnpaddedBase64(
    buildFrame({ frameType: FRAME_TYPE_MAIN, data: Uint8Array.of(6), index: 1, total: 2, docId }),
  );
  assert.equal(parsePages(state, main1), 1);
  const firstHash = ensureDocumentCiphertextAndHash(primaryDocumentRecord(state));
  const secondHash = ensureDocumentCiphertextAndHash(primaryDocumentRecord(state));
  assert.ok(firstHash instanceof Uint8Array);
  assert.deepEqual(Array.from(firstHash), Array.from(secondHash));
});

test("updateAuthStatus preserves invalid AUTH payload state", async () => {
  const state = createInitialState();
  const ciphertext = Uint8Array.of(1, 2, 9);
  const docHash = blake2b256(ciphertext);
  const docId = docHash.slice(0, 8);
  parseScannedPage(state, {
    bytes: buildFrame({ frameType: FRAME_TYPE_MAIN, docId, data: ciphertext }),
  });
  parseScannedPage(state, {
    bytes: buildFrame({ frameType: FRAME_TYPE_AUTH, docId, data: Uint8Array.of(1, 2, 3) }),
  });

  await updateAuthStatus(state);

  assert.equal(state.documents.get(bytesToHex(docId)).authStatus, "invalid payload");
  assert.equal(primaryDocumentRecord(state).authStatus, "invalid payload");
});

test("parseScannedPage accepts raw frame bytes above text payload char limits", () => {
  const docId = Uint8Array.of(5, 5, 5, 5, 5, 5, 5, 5);
  const largeFrame = buildFrame({
    frameType: FRAME_TYPE_MAIN,
    data: new Uint8Array(2_500).fill(0x7a),
    index: 0,
    total: 1,
    docId,
  });
  const asText = toUnpaddedBase64(largeFrame);
  assert.ok(asText.length > MAX_QR_PAYLOAD_CHARS);

  const textOnlyState = createInitialState();
  assert.throws(
    () => parsePages(textOnlyState, asText),
    /input is neither valid QR payloads nor valid fallback text/,
  );

  const scannedState = createInitialState();
  assert.equal(parseScannedPage(scannedState, { bytes: largeFrame }), 1);
  assert.equal(primaryDocumentRecord(scannedState).mainFrames.size, 1);
  assert.equal(scannedState.errors, 0);
});

test("parseScannedPage and parseScannedPage fall back to text when bytes are ascii payload text", () => {
  const mainFrameText = toUnpaddedBase64(
    buildFrame({
      frameType: FRAME_TYPE_MAIN,
      data: Uint8Array.of(1, 2, 3),
      index: 0,
      total: 1,
      docId: Uint8Array.of(6, 6, 6, 6, 6, 6, 6, 6),
    }),
  );
  const mainAsciiBytes = Uint8Array.from(mainFrameText, (char) => char.charCodeAt(0));
  const mainState = createInitialState();
  assert.equal(parseScannedPage(mainState, { bytes: mainAsciiBytes, text: mainFrameText }), 1);
  assert.equal(primaryDocumentRecord(mainState).mainFrames.size, 1);
  assert.equal(mainState.errors, 0);

  const shardFrameText = toUnpaddedBase64(
    buildFrame({
      frameType: FRAME_TYPE_KEY,
      data: encodeCbor(shardPayload({ shareIndex: 1, shareHex: FIXTURE_SHARES.share1 })),
      docId: Uint8Array.of(7, 7, 7, 7, 7, 7, 7, 7),
    }),
  );
  const shardAsciiBytes = Uint8Array.from(shardFrameText, (char) => char.charCodeAt(0));
  const shardState = createInitialState();
  assert.equal(parseScannedPage(shardState, { bytes: shardAsciiBytes, text: shardFrameText }), 1);
  assert.equal(activeShardSetRecord(shardState).shardFrames.size, 1);
  assert.equal(shardState.shardErrors, 0);
});

test("parsePages supports fallback sections and handles invalid auth fallback", () => {
  const state = createInitialState();
  const main = buildFrame({ frameType: FRAME_TYPE_MAIN, data: Uint8Array.of(7), total: 1 });
  const badAuth = Uint8Array.of(0x41, 0x50, 0x01);
  const text = ["Main Frame:", encodeZBase32(main), "Auth Frame:", encodeZBase32(badAuth)].join(
    "\n",
  );

  const added = parsePages(state, text);
  assert.equal(added, 1);
  assert.equal(primaryDocumentRecord(state).mainFrames.size, 1);
  assert.equal(documentCounts(state).authErrors, 1);
});

test("parsePages accepts AUTH-only marked fallback sections", () => {
  const state = createInitialState();
  const docId = Uint8Array.of(8, 8, 8, 8, 8, 8, 8, 8);
  const authFrame = buildFrame({
    frameType: FRAME_TYPE_AUTH,
    docId,
    data: encodeCbor({
      version: AUTH_VERSION,
      hash: new Uint8Array(32).fill(0x11),
      pub: AUTH_SIGN_PUB,
      sig: new Uint8Array(64).fill(0x22),
    }),
  });
  const text = ["Auth Frame:", encodeZBase32(authFrame)].join("\n");

  const added = parsePages(state, text);
  assert.equal(added, 1);
  assert.equal(primaryDocumentRecord(state), null);
  assert.equal(state.documents.get(bytesToHex(docId)).authPayload.version, AUTH_VERSION);
  assert.equal(documentCounts(state).authErrors, 0);
});

test("parsePages rejects unreadable lines under a heading", () => {
  const main = buildFrame({ frameType: FRAME_TYPE_MAIN, data: Uint8Array.of(7) });
  const shard = buildFrame({ frameType: FRAME_TYPE_KEY, data: encodeCbor(shardPayload({})) });
  for (const lines of [
    ["Main Frame:", encodeZBase32(main), "not-valid-line!"],
    ["Shard Frame:", encodeZBase32(shard), "not-valid-line!"],
    ["Shard Frame:", "not-zbase32!!!"],
  ]) {
    const text = lines.join("\n");
    assert.throws(
      () => parsePages(createInitialState(), text),
      /outside the z-base-32 alphabet/,
      text,
    );
  }
});

test("detectSection only matches explicit fallback headers", () => {
  assert.equal(detectSection("=== Main Frame ==="), "main");
  assert.equal(detectSection("Auth Frame:"), "auth");
  for (const heading of ["KEY FRAME", "Shard Frame:", "SHARD PAYLOAD"]) {
    assert.equal(detectSection(heading), "shard");
  }
  for (const other of ["zzmain framezz", "constructor", ""]) {
    assert.equal(detectSection(other), null);
  }
});

test("parsePages rejects invalid non-empty fallback lines", () => {
  const state = createInitialState();
  const main = buildFrame({ frameType: FRAME_TYPE_MAIN, data: Uint8Array.of(7), total: 1 });
  const text = ["Main Frame:", encodeZBase32(main), "not-valid-line!"].join("\n");

  assert.throws(() => parsePages(state, text), /outside the z-base-32 alphabet/);
});

test("parsePages rejects content before a marked fallback section", () => {
  const state = createInitialState();
  const main = buildFrame({ frameType: FRAME_TYPE_MAIN, data: Uint8Array.of(7), total: 1 });
  const text = ["stray-line", "Main Frame:", encodeZBase32(main)].join("\n");

  assert.throws(
    () => parsePages(state, text),
    /unexpected content before the first marked fallback section/,
  );
});

test("parsePages rejects invalid non-empty fallback lines", () => {
  const state = createInitialState();
  const shard = buildFrame({
    frameType: FRAME_TYPE_KEY,
    data: encodeCbor(shardPayload({ shareIndex: 1, shareHex: FIXTURE_SHARES.share1 })),
  });
  const text = ["Shard Frame:", encodeZBase32(shard), "not-valid-line!"].join("\n");

  assert.throws(() => parsePages(state, text), /outside the z-base-32 alphabet/);
});

test("frames that break the format are refused and add nothing", () => {
  const mainFrame = (fields) =>
    buildFrame({ frameType: FRAME_TYPE_MAIN, data: Uint8Array.of(1), ...fields });
  const withByte = (offset, value) => {
    const frame = mainFrame();
    frame[offset] = value;
    return frame;
  };
  const authData = encodeCbor({
    version: AUTH_VERSION,
    hash: new Uint8Array(32),
    pub: new Uint8Array(32),
    sig: new Uint8Array(64),
  });
  const notInput = "input is neither valid QR payloads nor valid fallback text";
  for (const [frame, message, pastedMessage = notInput] of [
    [Uint8Array.of(0x41, 0x50, 0x01), "frame too short"],
    [withByte(0, 0x00), "bad magic", "invalid z-base-32 text: nonzero unused tail bits"],
    [withByte(2, 0x02), "unsupported frame version: 2"],
    [mainFrame({ total: 4097 }), "MAIN_DOCUMENT total exceeds MAX_MAIN_FRAME_TOTAL (4096): 4097"],
    [mainFrame({ total: 5_000 }), "MAIN_DOCUMENT total exceeds MAX_MAIN_FRAME_TOTAL (4096): 5000"],
    [mutateFrameCrc(mainFrame()), "crc mismatch"],
    [
      buildFrame({ frameType: FRAME_TYPE_AUTH, data: authData, index: 1, total: 2 }),
      "AUTH payload must be a single-frame payload (index=0,total=1)",
    ],
    [
      buildFrame({ frameType: FRAME_TYPE_KEY, data: encodeCbor(shardPayload({})), total: 2 }),
      "KEY_DOCUMENT payload must be a single-frame payload (index=0,total=1)",
    ],
    [mainFrame({ index: 1, total: 1 }), "index must be < total"],
  ]) {
    assert.throws(() => decodeFrame(frame), { message }, message);

    const state = createInitialState();
    assert.throws(
      () => parsePages(state, toUnpaddedBase64(frame)),
      { message: pastedMessage },
      message,
    );
    assert.deepEqual([state.documents.size, state.shardSets.size], [0, 0], message);
  }
});

test("parsePages rejects malformed frame encodings", () => {
  const badFrames = [
    Uint8Array.of(0x41, 0x50, 0x01),
    (() => {
      const frame = buildFrame({ frameType: FRAME_TYPE_MAIN, data: Uint8Array.of(1) });
      frame[0] = 0x00;
      return frame;
    })(),
    (() => {
      const frame = buildFrame({ frameType: FRAME_TYPE_MAIN, data: Uint8Array.of(1) });
      frame[2] = 0x02;
      return frame;
    })(),
    (() => {
      const frame = buildFrame({ frameType: FRAME_TYPE_MAIN, data: Uint8Array.of(1), total: 4097 });
      return frame;
    })(),
    mutateFrameCrc(buildFrame({ frameType: FRAME_TYPE_MAIN, data: Uint8Array.of(1) })),
  ];

  for (const frame of badFrames) {
    const state = createInitialState();
    assert.throws(
      () => parsePages(state, toUnpaddedBase64(frame)),
      /(bad magic|unsupported frame version|overlong varint|crc mismatch|invalid z-base-32 text: nonzero unused tail bits|neither valid QR payloads nor valid fallback text)/,
    );
  }
});

test("parsePages handles duplicates, conflicts, and fallback", () => {
  const state = createInitialState();
  const docId = Uint8Array.of(4, 4, 4, 4, 4, 4, 4, 4);
  const first = buildFrame({
    frameType: FRAME_TYPE_KEY,
    data: encodeCbor(shardPayload({ shareIndex: 1, shareHex: FIXTURE_SHARES.share1 })),
    docId,
  });
  const duplicate = buildFrame({
    frameType: FRAME_TYPE_KEY,
    data: encodeCbor(shardPayload({ shareIndex: 1, shareHex: FIXTURE_SHARES.share1 })),
    docId,
  });
  const conflictSameIndex = buildFrame({
    frameType: FRAME_TYPE_KEY,
    data: encodeCbor(shardPayload({ shareIndex: 1, shareHex: FIXTURE_SHARES.share2 })),
    docId,
  });
  const conflictDoc = buildFrame({
    frameType: FRAME_TYPE_KEY,
    data: encodeCbor(shardPayload({ shareIndex: 2, shareHex: FIXTURE_SHARES.share2 })),
    docId: Uint8Array.of(8, 8, 8, 8, 8, 8, 8, 8),
  });

  assert.equal(parsePages(state, toUnpaddedBase64(first)), 1);
  assert.equal(parsePages(state, toUnpaddedBase64(duplicate)), 0);
  assert.equal(parsePages(state, toUnpaddedBase64(conflictSameIndex)), 0);
  assert.equal(parsePages(state, toUnpaddedBase64(conflictDoc)), 1);
  assert.equal(state.shardSets.size, 2);
  assert.equal(activeShardSetRecord(state).shardFrames.size, 1);
  assert.equal(shardCounts(state).duplicates, 1);
  assert.equal(shardCounts(state).conflicts, 1);

  const fallbackState = createInitialState();
  const fallbackText = ["Shard Frame:", encodeZBase32(first)].join("\n");
  assert.equal(parsePages(fallbackState, fallbackText), 1);

  const keyFallbackState = createInitialState();
  const keyFallbackText = ["Key Frame:", encodeZBase32(first)].join("\n");
  assert.equal(parsePages(keyFallbackState, keyFallbackText), 1);

  assert.throws(
    () => parsePages(createInitialState(), "Shard Frame:\nnot-zbase32!!!"),
    /outside the z-base-32 alphabet/,
  );
});

test("decodeShardPayload supports legacy v1 shards and ignores legacy set_id", () => {
  const payload = decodeShardPayload(
    encodeCbor(
      shardPayload({
        version: LEGACY_SHARD_VERSION,
        shardSetId: hexToBytes(PYTHON_V2_SHARD_SET_ID_HEX),
      }),
    ),
  );

  assert.equal(payload.version, LEGACY_SHARD_VERSION);
  assert.equal(payload.shardSetId, null);
});

test("decodeShardPayload accepts Python v2 shard payload and requires set_id", () => {
  const payload = decodeShardPayload(bytesFromBase64(PYTHON_V2_SHARD_PAYLOAD_B64));

  assert.equal(payload.version, SHARD_VERSION);
  assert.equal(payload.keyType, SHARD_KEY_PASSPHRASE);
  assert.equal(payload.threshold, 2);
  assert.equal(payload.shareCount, 3);
  assert.equal(payload.shareIndex, 1);
  assert.equal(bytesToHex(payload.shardSetId), PYTHON_V2_SHARD_SET_ID_HEX);

  assert.throws(
    () => decodeShardPayload(encodeCbor(shardPayload({ version: SHARD_VERSION }))),
    /shard set_id must be 16 bytes/,
  );
});

test("verifyCollectedShardSignatures binds Python v2 signatures to set_id", async () => {
  const payload = decodeShardPayload(bytesFromBase64(PYTHON_V2_SHARD_PAYLOAD_B64));
  const state = createInitialState();
  const shards = createTestShardSet(state);
  shards.shardFrames.set(payload.shareIndex, payload);

  const result = await verifyCollectedShardSignatures(state);
  assert.equal(result.verified, 1);
  assert.equal(result.invalid, 0);

  const tamperedSetId = payload.shardSetId.slice();
  tamperedSetId[0] ^= 0xff;
  const tamperedState = createInitialState();
  const tamperedShards = createTestShardSet(tamperedState);
  tamperedShards.shardFrames.set(payload.shareIndex, { ...payload, shardSetId: tamperedSetId });

  const tamperedResult = await verifyCollectedShardSignatures(tamperedState);
  assert.equal(tamperedResult.verified, 0);
  assert.equal(tamperedResult.invalid, 1);
  assert.equal(tamperedShards?.shardFrames.size ?? 0, 0);
});

test("verifyCollectedShardSignatures uses portable verification when WebCrypto is unavailable", async () => {
  const original = globalThis.crypto;
  const payload = decodeShardPayload(bytesFromBase64(PYTHON_V2_SHARD_PAYLOAD_B64));
  const state = createInitialState();
  const shards = createTestShardSet(state);
  shards.shardFrames.set(payload.shareIndex, payload);

  try {
    delete globalThis.crypto;
    const result = await verifyCollectedShardSignatures(state);
    assert.equal(result.verified, 1);
    assert.equal(result.invalid, 0);
    assert.equal(shards.shardFrames.get(payload.shareIndex).signatureVerified, true);
  } finally {
    if (original) {
      globalThis.crypto = original;
    }
  }
});

test("parseScannedPage keeps same-share shards when signature differs", () => {
  const state = createInitialState();
  const docId = Uint8Array.of(4, 4, 4, 4, 4, 4, 4, 4);
  const firstSignature = new Uint8Array(64);
  const first = buildFrame({
    frameType: FRAME_TYPE_KEY,
    data: encodeCbor(
      shardPayload({
        shareIndex: 1,
        shareHex: FIXTURE_SHARES.share1,
        signature: firstSignature,
      }),
    ),
    docId,
  });
  const secondSignature = new Uint8Array(64).fill(7);
  const second = buildFrame({
    frameType: FRAME_TYPE_KEY,
    data: encodeCbor(
      shardPayload({
        shareIndex: 1,
        shareHex: FIXTURE_SHARES.share1,
        signature: secondSignature,
      }),
    ),
    docId,
  });

  assert.equal(parseScannedPage(state, { bytes: first }), 1);
  assert.equal(parseScannedPage(state, { bytes: second }), 0);
  assert.equal(shardCounts(state).conflicts, 1);
  assert.deepEqual(activeShardSetRecord(state).shardFrames.get(1).signature, firstSignature);
});

test("sheets bound to the second of two scanned documents unlock it", () => {
  const state = createInitialState();
  const firstCiphertext = Uint8Array.of(1, 2, 3);
  const secondCiphertext = Uint8Array.of(4, 5, 6);
  const secondHash = blake2b256(secondCiphertext);
  for (const data of [firstCiphertext, secondCiphertext]) {
    parseScannedPage(state, {
      bytes: buildFrame({
        frameType: FRAME_TYPE_MAIN,
        docId: blake2b256(data).slice(0, 8),
        data,
      }),
    });
  }
  for (const [shareIndex, shareHex] of [
    [1, FIXTURE_SHARES.share1],
    [2, FIXTURE_SHARES.share2],
  ]) {
    parseScannedPage(state, {
      bytes: buildFrame({
        frameType: FRAME_TYPE_KEY,
        docId: secondHash.slice(0, 8),
        data: encodeCbor(shardPayload({ shareIndex, shareHex, docHash: secondHash })),
      }),
    });
  }
  for (const record of state.shardSets.values()) {
    for (const payload of record.shardFrames.values()) {
      payload.signatureVerified = true;
    }
  }

  assert.equal(shardCounts(state).conflicts, 0);
  assert.equal(autoRecoverShardSecret(state), true);
  assert.equal(state.recoveredShardSecret, FIXTURE_PASSPHRASE);
  assert.equal(state.agePassphrase, FIXTURE_PASSPHRASE);
});

test("signed v2 root-bound replacement sheets unlock without a later head; old head-bound sets need their target", async () => {
  for (const bindToHead of [false, true]) {
    const state = createInitialState();
    const { docHash: rootHash } = addAuthenticatedDocument(state, Uint8Array.of(21, 22, 23));
    const headCiphertext = Uint8Array.of(24, 25, 26);
    const boundHash = bindToHead ? blake2b256(headCiphertext) : rootHash;
    for (const [shareIndex, shareHex] of [
      [1, FIXTURE_SHARES.share1],
      [2, FIXTURE_SHARES.share2],
    ]) {
      const payload = shardPayload({
        version: SHARD_VERSION,
        shareIndex,
        shareHex,
        docHash: boundHash,
        signPub: AUTH_SIGN_PUB,
        shardSetId: new Uint8Array(16).fill(0x19),
      });
      const unsignedPayload = { ...payload };
      delete unsignedPayload.sig;
      payload.sig = signSigningMessage(
        concatBytes([textEncoder.encode(SHARD_DOMAIN), encodeCbor(unsignedPayload)]),
        AUTH_SEED,
      );
      parseScannedPage(state, {
        bytes: buildFrame({
          frameType: FRAME_TYPE_KEY,
          docId: boundHash.slice(0, 8),
          data: encodeCbor(payload),
        }),
      });
    }
    await updateAuthStatus(state);
    const verification = await verifyCollectedShardSignatures(state);
    assert.equal(verification.verified, 2);
    assert.equal(verification.invalid, 0);
    assert.equal(autoRecoverShardSecret(state), !bindToHead);
    if (bindToHead) {
      assert.match(state.shardStatus.lines.join("\n"), /do not match the added backup/u);
      addAuthenticatedDocument(state, headCiphertext);
      await updateAuthStatus(state);
      assert.equal(autoRecoverShardSecret(state), true);
    }
    assert.equal(state.agePassphrase, FIXTURE_PASSPHRASE);
  }
});

test("shard recovery rejects shards outside verified non-primary document signing key", async () => {
  const state = createInitialState();
  addAuthenticatedDocument(state, Uint8Array.of(1, 2, 3));
  const { docHash, docId } = addAuthenticatedDocument(state, Uint8Array.of(4, 5, 6));
  await updateAuthStatus(state);
  assert.equal(primaryDocumentRecord(state).authStatus, "verified");
  assert.equal(state.documents.get(bytesToHex(docId)).authStatus, "verified");

  for (const [shareIndex, shareHex] of [
    [1, FIXTURE_SHARES.share1],
    [2, FIXTURE_SHARES.share2],
  ]) {
    parseScannedPage(state, {
      bytes: buildFrame({
        frameType: FRAME_TYPE_KEY,
        docId: docHash.slice(0, 8),
        data: encodeCbor(shardPayload({ shareIndex, shareHex, docHash })),
      }),
    });
  }
  for (const shardRecord of state.shardSets.values()) {
    for (const payload of shardRecord.shardFrames.values()) {
      payload.signatureVerified = true;
    }
  }

  assert.equal(autoRecoverShardSecret(state), false);
  assert.equal(state.shardStatus.type, "error");
  assert.match(state.shardStatus.lines.join("\n"), /use a different signing key from the backup/);
});

test("shard recovery clears a recovered secret when later AUTH rejects the signing key", () => {
  const state = createInitialState();
  const cipher = Uint8Array.of(8, 7, 6);
  const docHash = blake2b256(cipher);
  parseScannedPage(state, {
    bytes: buildFrame({
      frameType: FRAME_TYPE_MAIN,
      docId: docHash.slice(0, 8),
      data: cipher,
    }),
  });
  for (const [shareIndex, shareHex] of [
    [1, FIXTURE_SHARES.share1],
    [2, FIXTURE_SHARES.share2],
  ]) {
    parseScannedPage(state, {
      bytes: buildFrame({
        frameType: FRAME_TYPE_KEY,
        docId: docHash.slice(0, 8),
        data: encodeCbor(shardPayload({ shareIndex, shareHex, docHash })),
      }),
    });
  }
  for (const record of state.shardSets.values()) {
    for (const payload of record.shardFrames.values()) {
      payload.signatureVerified = true;
    }
  }

  assert.equal(autoRecoverShardSecret(state), true);
  assert.equal(state.recoveredShardSecret, FIXTURE_PASSPHRASE);
  assert.equal(state.agePassphrase, FIXTURE_PASSPHRASE);

  const record = state.documents.get(bytesToHex(docHash.slice(0, 8)));
  record.authStatus = "verified";
  record.authSignPubHex = bytesToHex(AUTH_SIGN_PUB);

  assert.equal(autoRecoverShardSecret(state), false);
  assert.equal(state.recoveredShardSecret, "");
  assert.equal(state.agePassphrase, "");
  assert.match(state.shardStatus.lines.join("\n"), /use a different signing key from the backup/);
});

test("shard recovery ignores a set with a different signing key when a valid set is available", () => {
  const state = createInitialState();
  const cipher = Uint8Array.of(6, 5, 4);
  const docHash = blake2b256(cipher);
  parseScannedPage(state, {
    bytes: buildFrame({
      frameType: FRAME_TYPE_MAIN,
      docId: docHash.slice(0, 8),
      data: cipher,
    }),
  });
  const record = state.documents.get(bytesToHex(docHash.slice(0, 8)));
  record.authStatus = "verified";
  record.authSignPubHex = bytesToHex(AUTH_SIGN_PUB);

  const wrongSignPub = new Uint8Array(32).fill(9);
  for (const signPub of [wrongSignPub, AUTH_SIGN_PUB]) {
    for (const [shareIndex, shareHex] of [
      [1, FIXTURE_SHARES.share1],
      [2, FIXTURE_SHARES.share2],
    ]) {
      parseScannedPage(state, {
        bytes: buildFrame({
          frameType: FRAME_TYPE_KEY,
          docId: docHash.slice(0, 8),
          data: encodeCbor(shardPayload({ shareIndex, shareHex, docHash, signPub })),
        }),
      });
    }
  }
  assert.equal(state.shardSets.size, 2);
  for (const shardRecord of state.shardSets.values()) {
    for (const payload of shardRecord.shardFrames.values()) {
      payload.signatureVerified = true;
    }
  }

  assert.equal(autoRecoverShardSecret(state), true);
  assert.equal(state.recoveredShardSecret, FIXTURE_PASSPHRASE);
  assert.equal(activeShardSetRecord(state).signPubHex, bytesToHex(AUTH_SIGN_PUB));
});

test("shard recovery blocks same-set shard conflicts", () => {
  const state = createInitialState();
  const cipher = Uint8Array.of(8, 8, 8);
  const docHash = blake2b256(cipher);
  parseScannedPage(state, {
    bytes: buildFrame({
      frameType: FRAME_TYPE_MAIN,
      docId: docHash.slice(0, 8),
      data: cipher,
    }),
  });
  for (const [shareIndex, shareHex] of [
    [1, FIXTURE_SHARES.share1],
    [2, FIXTURE_SHARES.share2],
    [1, FIXTURE_SHARES.share3],
  ]) {
    parseScannedPage(state, {
      bytes: buildFrame({
        frameType: FRAME_TYPE_KEY,
        docId: docHash.slice(0, 8),
        data: encodeCbor(shardPayload({ shareIndex, shareHex, docHash })),
      }),
    });
  }
  for (const shardRecord of state.shardSets.values()) {
    for (const payload of shardRecord.shardFrames.values()) {
      payload.signatureVerified = true;
    }
  }

  assert.equal(autoRecoverShardSecret(state), false);
  assert.equal(state.shardStatus.type, "error");
  assert.match(state.shardStatus.lines.join("\n"), /Two copies of the same recovery sheet/);
});

test("shard recovery matches reused root shards after extension-first scans", () => {
  const state = createInitialState();
  const rootCipher = Uint8Array.of(7, 8, 9);
  const extensionCipher = Uint8Array.of(10, 11, 12);
  const rootHash = blake2b256(rootCipher);
  const extensionHash = blake2b256(extensionCipher);
  parseScannedPage(state, {
    bytes: buildFrame({
      frameType: FRAME_TYPE_MAIN,
      docId: extensionHash.slice(0, 8),
      data: extensionCipher,
    }),
  });
  parseScannedPage(state, {
    bytes: buildFrame({
      frameType: FRAME_TYPE_MAIN,
      docId: rootHash.slice(0, 8),
      data: rootCipher,
    }),
  });
  for (const [shareIndex, shareHex] of [
    [1, FIXTURE_SHARES.share1],
    [2, FIXTURE_SHARES.share2],
  ]) {
    parseScannedPage(state, {
      bytes: buildFrame({
        frameType: FRAME_TYPE_KEY,
        docId: rootHash.slice(0, 8),
        data: encodeCbor(shardPayload({ shareIndex, shareHex, docHash: rootHash })),
      }),
    });
  }
  for (const record of state.shardSets.values()) {
    for (const payload of record.shardFrames.values()) {
      payload.signatureVerified = true;
    }
  }

  assert.equal(shardCounts(state).conflicts, 0);
  assert.equal(autoRecoverShardSecret(state), true);
  assert.equal(state.recoveredShardSecret, FIXTURE_PASSPHRASE);
});

test("ciphertext reconstruction enforces limits and missing frames", () => {
  const missingState = createInitialState();
  const missingDocument = createTestDocument(missingState);
  missingDocument.total = 1;
  assert.throws(() => reassembleCiphertext(missingDocument), /Add all parts of this backup/);

  const syncState = createInitialState();
  const syncDocument = createTestDocument(syncState);
  syncDocument.total = 1;
  syncDocument.mainFrames.set(0, { data: new Uint8Array(MAX_CIPHERTEXT_BYTES + 1) });
  syncCollectedCiphertext(syncState);
  assert.equal(syncDocument.ciphertext, null);
});

test("recoverSecretFromShards reconstructs known passphrase and rejects mismatches", () => {
  const makeShare = (index, hex) => ({
    keyType: SHARD_KEY_PASSPHRASE,
    threshold: 2,
    shareCount: 3,
    shareIndex: index,
    secretLen: FIXTURE_PASSPHRASE.length,
    share: hexToBytes(hex),
  });

  const recovered = recoverSecretFromShards([
    makeShare(1, FIXTURE_SHARES.share1),
    makeShare(2, FIXTURE_SHARES.share2),
  ]);
  assert.equal(new TextDecoder().decode(recovered), FIXTURE_PASSPHRASE);

  assert.throws(() => recoverSecretFromShards([]), /no shard payloads provided/);
  assert.throws(
    () => recoverSecretFromShards([makeShare(1, FIXTURE_SHARES.share1)]),
    /need at least 2 shard\(s\) to recover secret/,
  );
  assert.throws(
    () =>
      recoverSecretFromShards([
        makeShare(1, FIXTURE_SHARES.share1),
        { ...makeShare(2, FIXTURE_SHARES.share2), keyType: SHARD_KEY_SIGNING_SEED },
      ]),
    /key types do not match/,
  );
  assert.throws(
    () =>
      recoverSecretFromShards([
        makeShare(1, FIXTURE_SHARES.share1),
        { ...makeShare(2, FIXTURE_SHARES.share2), shareIndex: 1 },
      ]),
    /duplicate shard index/,
  );
  assert.throws(
    () =>
      recoverSecretFromShards([
        makeShare(1, FIXTURE_SHARES.share1),
        { ...makeShare(2, FIXTURE_SHARES.share2), share: hexToBytes("aa".repeat(15)) },
      ]),
    /multiple of block size/,
  );
  assert.throws(
    () =>
      recoverSecretFromShards([
        {
          ...makeShare(1, FIXTURE_SHARES.share1),
          version: SHARD_VERSION,
          shardSetId: hexToBytes("00".repeat(16)),
        },
        {
          ...makeShare(2, FIXTURE_SHARES.share2),
          version: SHARD_VERSION,
          shardSetId: hexToBytes("11".repeat(16)),
        },
      ]),
    /different shard sets/,
  );
});

test("autoRecoverShardSecret enforces gating and supports both secret types", () => {
  const baseCipher = Uint8Array.of(1, 2, 3);
  const baseHashHex = bytesToHex(blake2b256(baseCipher));

  const missingHashState = createInitialState();
  const missingHashShards = createTestShardSet(missingHashState);
  missingHashShards.threshold = 1;
  missingHashShards.shardFrames.set(1, {
    keyType: SHARD_KEY_PASSPHRASE,
    threshold: 1,
    shareCount: 1,
    shareIndex: 1,
    secretLen: 1,
    share: new Uint8Array(16),
  });
  assert.equal(autoRecoverShardSecret(missingHashState), false);
  assert.equal(missingHashState.shardStatus.type, "error");

  const missingCipherState = createInitialState();
  const missingCipherShards = createTestShardSet(missingCipherState);
  missingCipherShards.threshold = 1;
  missingCipherShards.docHashHex = baseHashHex;
  missingCipherShards.shardFrames.set(1, {
    keyType: SHARD_KEY_PASSPHRASE,
    threshold: 1,
    shareCount: 1,
    shareIndex: 1,
    secretLen: 1,
    share: new Uint8Array(16),
  });
  assert.equal(autoRecoverShardSecret(missingCipherState), false);
  assert.equal(missingCipherState.shardStatus.type, "warn");

  const passphraseState = createInitialState();
  const passphraseDocument = createTestDocument(passphraseState);
  const passphraseShards = createTestShardSet(passphraseState);
  passphraseDocument.total = 1;
  passphraseDocument.mainFrames.set(0, { data: baseCipher });
  passphraseShards.keyType = SHARD_KEY_PASSPHRASE;
  passphraseShards.threshold = 2;
  passphraseShards.docHashHex = baseHashHex;
  passphraseShards.shardFrames.set(1, {
    keyType: SHARD_KEY_PASSPHRASE,
    threshold: 2,
    shareCount: 3,
    shareIndex: 1,
    secretLen: FIXTURE_PASSPHRASE.length,
    share: hexToBytes(FIXTURE_SHARES.share1),
  });
  passphraseShards.shardFrames.set(2, {
    keyType: SHARD_KEY_PASSPHRASE,
    threshold: 2,
    shareCount: 3,
    shareIndex: 2,
    secretLen: FIXTURE_PASSPHRASE.length,
    share: hexToBytes(FIXTURE_SHARES.share2),
  });
  assert.equal(autoRecoverShardSecret(passphraseState), false);
  assert.equal(passphraseState.shardStatus.type, "warn");
  assert.match(
    passphraseState.shardStatus.lines.join("\n"),
    /have not passed their signature checks/,
  );
  for (const payload of passphraseShards.shardFrames.values()) {
    payload.signatureVerified = true;
  }
  assert.equal(autoRecoverShardSecret(passphraseState), true);
  assert.equal(passphraseState.recoveredShardSecret, FIXTURE_PASSPHRASE);
  assert.equal(passphraseState.agePassphrase, FIXTURE_PASSPHRASE);

  const seed = hexToBytes("11".repeat(32));
  const signingState = createInitialState();
  const signingDocument = createTestDocument(signingState);
  const signingShards = createTestShardSet(signingState);
  signingDocument.total = 1;
  signingDocument.mainFrames.set(0, { data: baseCipher });
  signingShards.keyType = SHARD_KEY_SIGNING_SEED;
  signingShards.threshold = 1;
  signingShards.docHashHex = baseHashHex;
  signingShards.shardFrames.set(1, {
    keyType: SHARD_KEY_SIGNING_SEED,
    threshold: 1,
    shareCount: 1,
    shareIndex: 1,
    secretLen: 32,
    share: seed,
    signatureVerified: true,
  });
  assert.equal(autoRecoverShardSecret(signingState), true);
  assert.equal(signingState.recoveredShardSecret, bytesToHex(seed));
});

test("autoRecoverShardSecret reports ciphertext reassembly failures as shardStatus errors", () => {
  const state = createInitialState();
  const document = createTestDocument(state);
  const shards = createTestShardSet(state);
  document.total = 2;
  document.mainFrames.set(0, { data: new Uint8Array(MAX_CIPHERTEXT_BYTES) });
  document.mainFrames.set(1, { data: Uint8Array.of(1) });
  shards.threshold = 1;
  shards.docHashHex = "00".repeat(32);
  shards.shardFrames.set(1, {
    keyType: SHARD_KEY_PASSPHRASE,
    threshold: 1,
    shareCount: 1,
    shareIndex: 1,
    secretLen: 1,
    share: new Uint8Array(16),
  });

  assert.equal(autoRecoverShardSecret(state), false);
  assert.equal(state.shardStatus.type, "error");
  assert.match(state.shardStatus.lines.join("\n"), /The backup could not be checked/);
});

test("a retained sheet check is invalidated by a change of any field", async () => {
  const payload = decodeShardPayload(bytesFromBase64(PYTHON_V2_SHARD_PAYLOAD_B64));
  const verifiedState = createInitialState();
  createTestShardSet(verifiedState).shardFrames.set(payload.shareIndex, payload);
  assert.equal((await verifyCollectedShardSignatures(verifiedState)).verified, 1);

  const fields = [
    "version",
    "threshold",
    "shareCount",
    "shareIndex",
    "secretLen",
    "keyType",
    "share",
    "docHash",
    "signPub",
    "signature",
    "shardSetId",
  ];
  const results = {};
  for (const field of fields) {
    const draft = cloneShardPayload(payload);
    if (draft[field] instanceof Uint8Array) draft[field][0] ^= 1;
    else if (typeof draft[field] === "number") draft[field] += 1;
    else draft[field] = SHARD_KEY_SIGNING_SEED;
    draft.signatureVerified = true;
    const state = createInitialState();
    const shards = createTestShardSet(state);
    shards.shardFrames.set(payload.shareIndex, draft);
    const counts = await verifyCollectedShardSignatures(state);
    results[field] = { ...counts, kept: shards.shardFrames.size };
  }
  const refused = { verified: 0, invalid: 1, kept: 0 };
  assert.deepEqual(results, Object.fromEntries(fields.map((field) => [field, refused])));
});

for (const field of [
  "version",
  "threshold",
  "shareCount",
  "shareIndex",
  "secretLen",
  "keyType",
  "share",
  "docHash",
  "signPub",
  "signature",
  "shardSetId",
]) {
  test(`a retained sheet check is invalidated by a changed ${field}`, async () => {
    const state = createInitialState();
    const shards = createTestShardSet(state);
    const payload = decodeShardPayload(bytesFromBase64(PYTHON_V2_SHARD_PAYLOAD_B64));
    shards.shardFrames.set(payload.shareIndex, payload);
    assert.equal((await verifyCollectedShardSignatures(state)).verified, 1);
    const draft = cloneShardPayload(payload);
    if (draft[field] instanceof Uint8Array) draft[field][0] ^= 1;
    else if (typeof draft[field] === "number") draft[field] += 1;
    else draft[field] = SHARD_KEY_SIGNING_SEED;
    draft.signatureVerified = true;
    shards.shardFrames.set(payload.shareIndex, draft);
    assert.deepEqual(await verifyCollectedShardSignatures(state), { verified: 0, invalid: 1 });
    assert.equal(shards.shardFrames.size, 0);
  });
}
