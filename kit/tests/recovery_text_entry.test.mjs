import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { filterZBase32Lines, tidyRecoveryText } from "../lib/encoding.js";
import { parseAutoPayload } from "../app/frames_parse.js";
import { createInitialState } from "../app/state/initial.js";
import { primaryDocumentRecord } from "../app/documents/store.js";
import { FRAME_TYPE_MAIN } from "../app/constants.js";
import { buildFrame, encodeZBase32 } from "./protocol_test_data.mjs";

const cases = JSON.parse(
  readFileSync(new URL("../../tests/fixtures/recovery_text_entry.json", import.meta.url)),
);
test("recovery text cleanup matches the app and is idempotent", () => {
  for (const item of cases) {
    const cleaned = tidyRecoveryText(item.input);
    assert.equal(cleaned, item.expected);
    assert.equal(tidyRecoveryText(cleaned), cleaned);
  }
  for (const invalid of ["01. 02. ybnr", "١. ybnr", "01 ybnr", "01. K"])
    assert.throws(
      () => filterZBase32Lines(tidyRecoveryText(invalid)),
      /outside the z-base-32 alphabet/,
    );
  assert.deepEqual(filterZBase32Lines(tidyRecoveryText("01. 1934 99 ybnr")), ["1934 99 ybnr"]);
});

test("icons copied after the text are ignored but bad lines are still refused", () => {
  const data = Uint8Array.of(19, 34, 99, 1);
  const encoded = encodeZBase32(buildFrame({ frameType: FRAME_TYPE_MAIN, data, total: 1 }));
  const rows = encoded.match(/.{1,20}/g).map((line, index) => [`${index + 16}.`, line]);
  const sameLine = rows.map(([label, line]) => `${label} ${line} \ue86c`).join("\n");
  // Some PDF readers copy each column onto its own line.
  const ownLines = rows.map(([label, line]) => `${label}\n\n${line}\n\n\ue86c`).join("\n\n");
  for (const text of [sameLine, ownLines]) {
    for (const input of [text, `Main Frame\n${text}`, tidyRecoveryText(text)]) {
      const state = createInitialState();
      assert.equal(parseAutoPayload(state, input), 1);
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
    assert.throws(() => filterZBase32Lines(tidyRecoveryText(invalid)), /outside the z-base-32/);
    assert.throws(() => parseAutoPayload(createInitialState(), `${sameLine}\n${invalid}`));
  }
  assert.throws(() => parseAutoPayload(createInitialState(), "16.\n\ue86c"), /neither valid/);
});

test("numbered paper text and tidied text recover the same frame", () => {
  const data = Uint8Array.of(19, 34, 99, 1);
  const encoded = encodeZBase32(buildFrame({ frameType: FRAME_TYPE_MAIN, data, total: 1 }));
  const text = encoded
    .match(/.{1,20}/g)
    .map((line, index) => `${index + 1}. \t${line.slice(0, 4)}\u00a0${line.slice(4)}  `)
    .join("\r\n");
  for (const input of [text, tidyRecoveryText(text)]) {
    const state = createInitialState();
    assert.equal(parseAutoPayload(state, input), 1);
    assert.deepEqual(primaryDocumentRecord(state).mainFrames.get(0).data, data);
  }
});
