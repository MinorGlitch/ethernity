import { createView } from "../../app/ui/view.js";
import { cloneState, createInitialState } from "../../app/state/initial.js";
import { reducer } from "../../app/state/reducer.js";
import { updateField } from "../../app/actions_collect.js";
import { addMainDocumentFrame } from "../../app/documents/store.js";
import { addShardPayloadFrame } from "../../app/shard_store.js";
import { SHARD_KEY_PASSPHRASE, SHARD_KEY_SIGNING_SEED } from "../../app/constants.js";

function check(condition, message) {
  if (!condition) throw new Error(message);
}

export function checkProgressUpdates(root) {
  const view = createView(root, () => {});
  let state = createInitialState();
  const frame = (id, index = 0) => ({
    docId: new Uint8Array(8).fill(id),
    total: 2,
    index,
    data: new Uint8Array([index]),
  });
  const shard = {
    version: 2,
    threshold: 2,
    shareCount: 3,
    secretLen: 32,
    shareIndex: 1,
    share: new Uint8Array([1]),
    signature: new Uint8Array(64),
    docHash: new Uint8Array(32),
    signPub: new Uint8Array(32),
    shardSetId: new Uint8Array(16),
  };
  addMainDocumentFrame(state, frame(1));
  addShardPayloadFrame(state, frame(1), { ...shard, keyType: SHARD_KEY_PASSPHRASE });
  view.update(state);
  view.lock(false);

  const dispatch = (action) => {
    state = reducer(state, action);
    view.update(state);
  };
  const publish = (patch) => dispatch({ type: "PATCH_STATE", patch, baseRevision: state.revision });
  const rows = () => Array.from(view.get("progress").children);
  const shown = () =>
    rows().map((row) => {
      const parts = Array.from(row.querySelectorAll("i"), (part) => (part.className ? "#" : "-"));
      return `${row.firstChild.textContent} ${parts.join("")} ${row.querySelector("small").textContent}`;
    });
  const expectRows = (message, ...expected) =>
    check(shown().join("|") === expected.join("|"), `${message}: ${shown().join("|")}`);

  expectRows("Wrong progress", "Backup #- 1 missing", "Passphrase sheets #- 1 of 2 needed");
  const originalRows = rows();
  for (const [key, text] of [
    ["payloadText", "draft backup"],
    ["agePassphrase", "edited"],
    ["extensionTargetText", "root"],
    ["expectedHeadDocHashText", "ab".repeat(32)],
    ["freshnessUnknownAcknowledged", true],
  ]) {
    updateField(dispatch, () => state, key, text);
  }
  publish({ frameStatus: { lines: ["Try another copy."], type: "error" } });
  publish({ shardStatus: { lines: ["Recovered your passphrase."], type: "ok" } });
  check(
    rows().every((row, index) => row === originalRows[index]),
    "Text edits or status updates rebuilt the progress",
  );
  check(
    view.get("page-status").querySelector(".error").textContent === "Try another copy." &&
      view.get("page-status").querySelector(".ok").textContent === "Recovered your passphrase.",
    "New status messages were not shown together",
  );

  const collected = cloneState(state);
  addMainDocumentFrame(collected, frame(1, 1));
  addMainDocumentFrame(collected, frame(2, 1));
  addShardPayloadFrame(collected, frame(1), {
    ...shard,
    keyType: SHARD_KEY_PASSPHRASE,
    shareIndex: 2,
  });
  addShardPayloadFrame(collected, frame(1), { ...shard, keyType: SHARD_KEY_SIGNING_SEED });
  publish({ documents: collected.documents, shardSets: collected.shardSets, payloadText: "" });
  expectRows(
    "New parts did not update the progress",
    "Backup 01010101 ## Complete",
    "Backup 02020202 -# 1 missing",
    "Passphrase sheets ## 2 of 2 needed",
    "Signing key sheets #- 1 of 2 needed",
  );
  check(view.get("add").className === "next", "Add is not the next step while parts are missing");

  const complete = cloneState(state);
  addMainDocumentFrame(complete, frame(2, 0));
  publish({ documents: complete.documents, freshnessUnknownAcknowledged: false });
  updateField(dispatch, () => state, "extensionTargetText", "latest");
  updateField(dispatch, () => state, "expectedHeadDocHashText", "");
  check(
    view.get("decrypt").className === "next" && view.get("add").className === "",
    "Unlock is not the next step after all parts are added",
  );
  check(
    view.get("decrypt").disabled &&
      view.get("decrypt-status").textContent.includes("newer updates may be missing"),
    "The page does not say why Unlock is disabled",
  );
  updateField(dispatch, () => state, "freshnessUnknownAcknowledged", true);
  check(
    !view.get("decrypt").disabled && view.get("decrypt-status").textContent === "",
    "The answered question is still shown",
  );

  publish({ recoveredShardSecret: "recovered" });
  check(
    view.get("secret").textContent.endsWith("recovered"),
    "A recovered secret that differs from the typed passphrase is not shown",
  );
  dispatch({ type: "RESET" });
  check(
    !rows().length &&
      !view.get("secret").textContent &&
      !view.get("page-status").textContent &&
      !view.get("decrypt-status").textContent,
    "Reset kept old progress or messages",
  );
}
