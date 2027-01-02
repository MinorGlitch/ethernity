import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { filterZBase32Lines } from "../lib/encoding.js";
import { parsePages } from "../app/frames_parse.js";
import { createInitialState } from "../app/state/initial.js";
import { FRAME_TYPE_MAIN } from "../app/constants.js";
import { buildFrame, encodeZBase32, primaryDocumentRecord } from "./protocol_test_data.mjs";

const cases = JSON.parse(
  readFileSync(new URL("../../tests/fixtures/recovery_text_entry.json", import.meta.url)),
);
// The app shows the cleaned text; the kit reads the same characters without rewriting it.
test("the kit reads text exactly as the app cleans it", () => {
  const accepted = new Map([
    ["YBNR fghj kmnp\nqrst\n", ["YBNRfghjkmnp", "qrst"]],
    [
      "AUTH FRAME\nybnr-fghj\n\nMAIN FRAME\nkmnp\n",
      ["AUTHFRAME", "ybnr-fghj", "MAINFRAME", "kmnp"],
    ],
    ["\n\n\n", []],
    ["ybnr fghj\n\n", ["ybnrfghj"]],
  ]);
  for (const { input, expected } of cases) {
    for (const text of [input, expected]) {
      if (accepted.has(expected)) {
        const lines = filterZBase32Lines(text).map((line) => line.replace(/\s/g, ""));
        assert.deepEqual(lines, accepted.get(expected), text);
      } else {
        assert.throws(() => filterZBase32Lines(text), /outside the z-base-32 alphabet/, text);
      }
    }
  }
  for (const invalid of ["01. 02. ybnr", "\u0661. ybnr", "01 ybnr", "01. \u212a"]) {
    assert.throws(() => filterZBase32Lines(invalid), /outside the z-base-32 alphabet/);
  }
  assert.deepEqual(filterZBase32Lines("01. 1934 99 ybnr"), ["1934 99 ybnr"]);
});

test("icons copied after the text are ignored but bad lines are still refused", () => {
  const data = Uint8Array.of(19, 34, 99, 1);
  const encoded = encodeZBase32(buildFrame({ frameType: FRAME_TYPE_MAIN, data, total: 1 }));
  const rows = encoded.match(/.{1,20}/g).map((line, index) => [`${index + 16}.`, line]);
  const sameLine = rows.map(([label, line]) => `${label} ${line} \ue86c`).join("\n");
  // Some PDF readers copy each column onto its own line.
  const ownLines = rows.map(([label, line]) => `${label}\n\n${line}\n\n\ue86c`).join("\n\n");
  for (const text of [sameLine, ownLines]) {
    for (const input of [text, `Main Frame\n${text}`]) {
      const state = createInitialState();
      assert.equal(parsePages(state, input), 1);
      assert.deepEqual(primaryDocumentRecord(state).mainFrames.get(0).data, data);
    }
  }
  for (const invalid of [
    "yb\ue86cnr",
    "\ue86c ybnr",
    "16. \ue86c ybnr \ue86c",
    "ybnr \u2713",
    "ybnr \u{f0000}",
    "ybnl \ue86c",
    "01. 02. ybnr \ue86c",
  ]) {
    assert.throws(() => filterZBase32Lines(invalid), /outside the z-base-32 alphabet/);
    assert.throws(() => parsePages(createInitialState(), `${sameLine}\n${invalid}`));
  }
  assert.throws(() => parsePages(createInitialState(), "16.\n\ue86c"), /neither valid/);
});

test("numbered paper text recovers its frame", () => {
  const data = Uint8Array.of(19, 34, 99, 1);
  const encoded = encodeZBase32(buildFrame({ frameType: FRAME_TYPE_MAIN, data, total: 1 }));
  const text = encoded
    .match(/.{1,20}/g)
    .map((line, index) => `${index + 1}. \t${line.slice(0, 4)}\u00a0${line.slice(4)}  `)
    .join("\r\n");
  const state = createInitialState();
  assert.equal(parsePages(state, text), 1);
  assert.deepEqual(primaryDocumentRecord(state).mainFrames.get(0).data, data);
});
