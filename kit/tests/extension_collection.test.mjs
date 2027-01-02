import { documentCounts } from "../app/documents/store.js";
import assert from "node:assert/strict";
import test from "node:test";
import { FRAME_TYPE_AUTH, FRAME_TYPE_MAIN } from "../app/constants.js";
import { documentIdentityFromCiphertext } from "../app/documents/identity.js";
import { addFrame } from "../app/frames_apply.js";
import { collectedRecoveryDocuments } from "../app/frames_cipher.js";
import { decodeFrame } from "../app/frames_protocol.js";
import { parsePages } from "../app/frames_parse.js";
import { createInitialState } from "../app/state/initial.js";
import { selectActionState, selectProgress } from "../app/state/selectors.js";
import { encodeCbor } from "../lib/cbor.js";
import { blake2b256 } from "../lib/blake2b.js";
import { bytesToHex } from "../lib/bytes.js";
import { buildFrame, primaryDocumentRecord } from "./protocol_test_data.mjs";
import {
  EXT1_DOC_ID,
  OTHER_SIGN_PUB,
  ROOT_SIGN_PUB,
  SIGNATURE,
  addSingleFrameDocument,
  docIdForCiphertext,
} from "./extension_test_data.mjs";

test("browser action state blocks latest recovery for AUTH-only extension records", () => {
  const state = createInitialState();
  state.agePassphrase = "pw";
  addSingleFrameDocument(state, { ciphertext: Uint8Array.of(0x38) });
  addFrame(
    state,
    decodeFrame(
      buildFrame({
        frameType: FRAME_TYPE_AUTH,
        docId: EXT1_DOC_ID,
        data: encodeCbor({
          version: 1,
          hash: new Uint8Array(32).fill(0xaa),
          pub: ROOT_SIGN_PUB,
          sig: SIGNATURE,
        }),
      }),
    ),
  );

  assert.equal(selectActionState(state).canDecryptCiphertext, false);
  state.expectedHeadDocHashText = "aa".repeat(32);
  state.extensionTargetText = "root";
  assert.equal(selectActionState(state).canDecryptCiphertext, true);
  state.extensionTargetText = "1";
  assert.equal(selectActionState(state).canDecryptCiphertext, true);
});

test("invalid AUTH payloads block recovery", () => {
  const state = createInitialState();
  const frame = buildFrame({
    frameType: FRAME_TYPE_AUTH,
    docId: EXT1_DOC_ID,
    data: Uint8Array.of(0xff),
  });

  const added = parsePages(state, Buffer.from(frame).toString("base64").replace(/=+$/, ""));

  assert.equal(added, 0);
  assert.equal(documentCounts(state).authErrors, 1);
  state.agePassphrase = "pw";
  assert.equal(selectActionState(state).canDecryptCiphertext, false);
  assert.match(selectActionState(state).decryptDisabledReason, /AUTH section could not be read/);
});

test("collected recovery documents reject frame doc_id not derived from ciphertext", () => {
  const state = createInitialState();
  const ciphertext = Uint8Array.of(0x99);
  const fakeDocId = Uint8Array.from([1, 2, 3, 4, 5, 6, 7, 8]);

  addFrame(
    state,
    decodeFrame(buildFrame({ frameType: FRAME_TYPE_MAIN, docId: fakeDocId, data: ciphertext })),
  );

  assert.throws(() => collectedRecoveryDocuments(state), /document ID/);
});

test("collected recovery documents reject AUTH frames without MAIN documents", () => {
  const state = createInitialState();
  const ciphertext = Uint8Array.of(0x9a);
  addSingleFrameDocument(state, { ciphertext });
  addFrame(
    state,
    decodeFrame(
      buildFrame({
        frameType: FRAME_TYPE_AUTH,
        docId: EXT1_DOC_ID,
        data: encodeCbor({
          version: 1,
          hash: new Uint8Array(32).fill(0xab),
          pub: ROOT_SIGN_PUB,
          sig: SIGNATURE,
        }),
      }),
    ),
  );

  assert.throws(() => collectedRecoveryDocuments(state), /Add the MAIN section/);
});

test("frame collection reports a second AUTH section with other signed fields", () => {
  const ciphertext = Uint8Array.of(0x19);
  for (const [field, value] of [
    ["pub", OTHER_SIGN_PUB],
    ["hash", new Uint8Array(32).fill(0xaa)],
  ]) {
    const state = createInitialState();
    addSingleFrameDocument(state, { ciphertext });
    const auth = {
      version: 1,
      hash: blake2b256(ciphertext),
      pub: ROOT_SIGN_PUB,
      sig: SIGNATURE,
      [field]: value,
    };
    addFrame(
      state,
      decodeFrame(
        buildFrame({
          frameType: FRAME_TYPE_AUTH,
          docId: docIdForCiphertext(ciphertext),
          data: encodeCbor(auth),
        }),
      ),
    );

    assert.equal(documentCounts(state).authDuplicates, 0, field);
    assert.equal(documentCounts(state).authConflicts, 1, field);
    assert.equal(primaryDocumentRecord(state).authStatus, "conflicting auth payloads", field);
    state.agePassphrase = "pw";
    assert.equal(selectActionState(state).canDecryptCiphertext, false, field);
    assert.match(selectActionState(state).decryptDisabledReason, /Two AUTH sections/, field);
  }
});

test("ciphertext identity rejects non-byte inputs", () => {
  assert.throws(
    () => documentIdentityFromCiphertext("ciphertext"),
    /document ciphertext must be bytes/,
  );
});

test("browser action state requires an explicit latest freshness decision", () => {
  const state = createInitialState();
  state.agePassphrase = "pw";
  addSingleFrameDocument(state, { ciphertext: Uint8Array.of(0xa0) });

  const blocked = selectActionState(state);
  assert.equal(blocked.canDecryptCiphertext, false);
  assert.equal(
    blocked.decryptDisabledReason,
    "Enter the expected backup fingerprint, or confirm that newer updates may be missing.",
  );

  state.freshnessUnknownAcknowledged = true;
  assert.equal(selectActionState(state).canDecryptCiphertext, true);
});

test("browser action state accepts the inline latest head hash", () => {
  const state = createInitialState();
  state.agePassphrase = "pw";
  state.extensionTargetText = `latest:${"ab".repeat(32)}`;
  addSingleFrameDocument(state, { ciphertext: Uint8Array.of(0xa1) });

  assert.equal(selectActionState(state).canDecryptCiphertext, true);
});

test("multi-document collection waits for incomplete extensions before latest recovery", () => {
  const state = createInitialState();
  state.agePassphrase = "pw";
  addSingleFrameDocument(state, { ciphertext: Uint8Array.of(0xa3) });
  addFrame(
    state,
    decodeFrame(
      buildFrame({
        frameType: FRAME_TYPE_MAIN,
        docId: EXT1_DOC_ID,
        index: 0,
        total: 2,
        data: Uint8Array.of(0xa4),
      }),
    ),
  );

  state.expectedHeadDocHashText = bytesToHex(blake2b256(Uint8Array.of(0xa3)));
  assert.equal(selectProgress(state).complete, false);
  assert.equal(selectActionState(state).canDecryptCiphertext, false);

  state.extensionTargetText = "root";
  assert.equal(selectActionState(state).canDecryptCiphertext, true);
});
