import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { addPages } from "../app/actions_collect.js";
import {
  AUTH_VERSION,
  FRAME_TYPE_AUTH,
  FRAME_TYPE_KEY,
  FRAME_TYPE_MAIN,
  SHARD_KEY_PASSPHRASE,
} from "../app/constants.js";
import { documentCounts } from "../app/documents/store.js";
import { parsePages, parseScannedPage } from "../app/frames_parse.js";
import { createInitialState } from "../app/state/initial.js";
import { selectProgress } from "../app/state/selectors.js";
import { blake2b256 } from "../lib/blake2b.js";
import { encodeCbor } from "../lib/cbor.js";
import { buildFrame, createStore, encodeZBase32, toUnpaddedBase64 } from "./protocol_test_data.mjs";

test("shared recovery input vectors", async (t) => {
  const { kit_payload_cases, kit_shard_cases } = JSON.parse(
    readFileSync(
      new URL("../../tests/fixtures/recovery_parse_vectors.json", import.meta.url),
      "utf8",
    ),
  );
  assert.equal(kit_payload_cases.length, 4);
  assert.equal(kit_shard_cases.length, 3);
  for (const vector of [...kit_payload_cases, ...kit_shard_cases]) {
    await t.test(vector.name, () => {
      const parse = () => parsePages(createInitialState(), vector.input);
      if (vector.expect_error_contains) {
        assert.throws(parse, (error) => String(error).includes(vector.expect_error_contains));
      } else {
        assert.equal(parse(), vector.expect_added);
      }
    });
  }
});

const PUB = new Uint8Array(32).fill(7);

function backup(...bytes) {
  const data = Uint8Array.from(bytes);
  const hash = blake2b256(data);
  const docId = hash.slice(0, 8);
  const auth = { version: AUTH_VERSION, hash, pub: PUB, sig: new Uint8Array(64) };
  return {
    main: buildFrame({ frameType: FRAME_TYPE_MAIN, docId, data }),
    auth: buildFrame({ frameType: FRAME_TYPE_AUTH, docId, data: encodeCbor(auth) }),
    sheet: (index) =>
      buildFrame({
        frameType: FRAME_TYPE_KEY,
        docId,
        data: encodeCbor({
          version: 2,
          type: SHARD_KEY_PASSPHRASE,
          threshold: 2,
          share_count: 3,
          share_index: index,
          length: 16,
          share: new Uint8Array(16).fill(index),
          hash,
          pub: PUB,
          sig: new Uint8Array(64),
          set_id: new Uint8Array(16).fill(3),
        }),
      }),
  };
}

const typed = (heading, frame) => {
  const lines = encodeZBase32(frame).match(/.{1,40}/g);
  return [heading, ...lines.map((line, index) => `${index + 1}. ${line}`)].join("\n");
};
const shown = (state) => selectProgress(state).rows.map(({ label, note }) => `${label}: ${note}`);

const first = backup(1, 2, 3);
const second = backup(4, 5, 6);

for (const [name, text] of [
  ["QR text", [first.sheet(1), first.main, first.sheet(2), first.auth].map(toUnpaddedBase64)],
  [
    "typed text",
    [
      typed("SHARD PAYLOAD", first.sheet(1)),
      typed("Auth Frame", first.auth),
      typed("Main Frame", first.main),
      typed("KEY FRAME", first.sheet(2)),
    ],
  ],
]) {
  test(`backup pages and recovery sheets can share one paste of ${name}`, () => {
    const state = createInitialState();
    assert.equal(parsePages(state, text.join("\n\n")), 4);
    assert.deepEqual(shown(state), ["Backup: Complete", "Passphrase sheets: 2 of 2 needed"]);
    assert.equal(documentCounts(state).authErrors, 0);
  });
}

test("one paste can hold the typed text of several documents", () => {
  const state = createInitialState();
  const text = [first, second].flatMap(({ main, auth }) => [
    typed("AUTH FRAME", auth),
    typed("MAIN FRAME", main),
  ]);
  assert.equal(parsePages(state, text.join("\n")), 4);
  assert.equal(state.documents.size, 2);
  assert.equal(documentCounts(state).conflicts, 0);
  assert.equal(documentCounts(state).authConflicts, 0);
});

test("text that continues under a repeated heading is one part", () => {
  for (const [heading, frame] of [
    ["MAIN FRAME", first.main],
    ["SHARD PAYLOAD", first.sheet(1)],
  ]) {
    const [title, ...lines] = typed(heading, frame).split("\n");
    const state = createInitialState();
    assert.equal(parsePages(state, [title, lines[0], title, ...lines.slice(1)].join("\n")), 1);
  }
});

test("text with one unreadable part adds nothing", () => {
  const damaged = (heading, frame) => `${typed(heading, frame)}\nybnr`;
  for (const text of [
    [typed("MAIN FRAME", first.main), damaged("SHARD PAYLOAD", first.sheet(1))],
    [typed("SHARD PAYLOAD", first.sheet(1)), damaged("MAIN FRAME", first.main)],
    [damaged("SHARD PAYLOAD", first.sheet(1)), typed("SHARD PAYLOAD", first.sheet(2))],
    [typed("MAIN FRAME", first.main), toUnpaddedBase64(first.sheet(1))],
    [toUnpaddedBase64(first.main), typed("SHARD PAYLOAD", first.sheet(1))],
    [toUnpaddedBase64(first.main), "not a page"],
  ]) {
    const state = createInitialState();
    assert.throws(() => parsePages(state, text.join("\n")));
    assert.deepEqual([state.documents.size, state.shardSets.size], [0, 0]);
  }
});

test("unreadable AUTH text keeps the other parts and is reported", () => {
  for (const [name, auth] of [
    ["last byte missing", first.auth.slice(0, -1)],
    ["three bytes", Uint8Array.of(0x41, 0x50, 0x01)],
  ]) {
    const state = createInitialState();
    const text = [
      typed("MAIN FRAME", first.main),
      typed("AUTH FRAME", auth),
      typed("SHARD PAYLOAD", first.sheet(1)),
    ];
    let added;
    assert.doesNotThrow(() => {
      added = parsePages(state, text.join("\n"));
    }, name);
    assert.equal(added, 2, name);
    assert.equal(documentCounts(state).authErrors, 1, name);
  }
});

test("a heading without text is refused", () => {
  for (const heading of ["MAIN FRAME", "AUTH FRAME", "SHARD PAYLOAD"]) {
    assert.throws(() => parsePages(createInitialState(), heading), /no fallback lines found/);
  }
});

test("one scanner reads every kind of code", () => {
  const state = createInitialState();
  for (const frame of [first.sheet(1), first.main, first.auth]) {
    assert.equal(parseScannedPage(state, { bytes: frame }), 1);
  }
  assert.equal(parseScannedPage(state, { text: toUnpaddedBase64(first.sheet(2)) }), 1);
  assert.deepEqual(shown(state), ["Backup: Complete", "Passphrase sheets: 2 of 2 needed"]);
  assert.equal(parseScannedPage(state, { bytes: Uint8Array.of(1, 2, 3) }), 0);
  assert.equal(state.errors, 1);
});

test("pages stay in the box when they could not be read, and leave it when added", async () => {
  const store = createStore();
  const add = async (text) => {
    store.getState().payloadText = text;
    await addPages(store.dispatch, store.getState);
    return store.getState();
  };
  const refused = await add(`${typed("MAIN FRAME", first.main)}\nybnr`);
  assert.match(refused.payloadText, /^MAIN FRAME/);
  assert.equal(refused.frameStatus.type, "error");
  const fingerprint = "aa".repeat(32);
  store.getState().expectedHeadDocHashText = fingerprint;
  const errors = store.getState().errors;
  const json = await add(JSON.stringify({ expected_latest_head_hash: "bb".repeat(32) }));
  assert.equal(json.frameStatus.type, "error");
  assert.equal(json.errors, errors + 1);
  assert.equal(json.expectedHeadDocHashText, fingerprint);
  const added = await add([first.main, first.sheet(1)].map(toUnpaddedBase64).join("\n"));
  assert.equal(added.payloadText, "");
  assert.equal(added.frameStatus.lines[0], "Added 2 parts.");
  assert.equal((await add("  ")).frameStatus.lines[0], "Paste the text from a page first.");
});

test("a typed passphrase makes missing sheets unnecessary", () => {
  const state = createInitialState();
  parsePages(state, [first.main, first.sheet(1)].map(toUnpaddedBase64).join("\n"));
  assert.equal(selectProgress(state).complete, false);
  state.agePassphrase = "typed";
  assert.equal(selectProgress(state).complete, true);
});

test("frozen backup and sheet pages recover from one paste", async () => {
  const read = (name) =>
    readFileSync(
      new URL(`../../tests/fixtures/v1_1/golden/base64/sharded_embedded/${name}`, import.meta.url),
      "utf8",
    );
  const { passphrase } = JSON.parse(read("snapshot.json"));
  const store = createStore();
  store.getState().payloadText = [
    read("shard_payloads_threshold.txt"),
    read("main_payloads.txt"),
  ].join("\n");
  await addPages(store.dispatch, store.getState);
  assert.equal(store.getState().agePassphrase, passphrase);
  assert.equal(selectProgress(store.getState()).complete, true);
  assert.equal(selectProgress(store.getState()).secret, "");
});
