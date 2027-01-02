/*
 * Copyright (C) 2026 Alex Stoyanov
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation; either version 3 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License along with this program.
 * If not, see <https://www.gnu.org/licenses/>.
 */

import { clearRecoveryResult, dispatchPatch } from "./state_actions.js";
import { cancelActiveDecryptWork } from "./actions_recover.js";
import { updateAuthStatus } from "./auth.js";
import { syncCollectedCiphertext } from "./frames_cipher.js";
import { parsePages, parseScannedPage } from "./frames_parse.js";
import { verifyCollectedShardSignatures } from "./shard_auth.js";
import { autoRecoverShardSecret } from "./shards.js";
import { bumpError, cloneState, setStatus } from "./state/initial.js";
import { documentCounts } from "./documents/store.js";
import { shardCounts } from "./shard_store.js";

let collectionQueue = Promise.resolve();

const RECOVERY_INPUT_FIELDS = new Set([
  "payloadText",
  "agePassphrase",
  "extensionTargetText",
  "expectedHeadDocHashText",
  "freshnessUnknownAcknowledged",
]);

const ISSUES = ["errors", "shardErrors", "conflicts", "authErrors", "authConflicts"];

function pageCounts(state) {
  const pages = documentCounts(state);
  const sheets = shardCounts(state);
  return {
    ...pages,
    shardErrors: sheets.errors,
    conflicts: pages.conflicts + sheets.conflicts,
    duplicates: pages.duplicates + sheets.duplicates + pages.authDuplicates,
  };
}

function collectionStatus(added, failed, counts, before) {
  const parts = added - (counts.authDuplicates - before.authDuplicates);
  const lines = parts > 0 ? [`Added ${parts} ${parts === 1 ? "part" : "parts"}.`] : [];
  let type = "";
  if (counts.conflicts || counts.authConflicts) {
    lines.push(
      "Two copies of the same part contain different data. Start over with one matching page set.",
    );
    type = "error";
  } else if (counts.authErrors) {
    lines.push(
      "An AUTH section could not be read. Start over and add it again from the matching backup.",
    );
    type = "error";
  } else if (failed) {
    lines.push(
      "Some of this could not be read. Try again, one page at a time, with all of its text.",
    );
    type = "error";
  }
  if (!lines.length) {
    lines.push(
      counts.duplicates > before.duplicates
        ? "Already added. Continue with the next page."
        : "Paste the text from a page first.",
    );
  }
  return { lines, type };
}

export async function addPages(dispatch, getState, scanned) {
  // The Add button waits for the previous text. A scan must never be dropped.
  if (scanned === undefined && getState().isAddingFrames) return;
  const parsed = cloneState(getState());
  const before = pageCounts(parsed);
  const { added, failed } =
    scanned === undefined
      ? parseTextWithErrors(parsed, parsed.payloadText)
      : { added: parseScannedPage(parsed, scanned), failed: false };
  const counts = pageCounts(parsed);
  const hasIssues = ISSUES.some((key) => counts[key] !== before[key]);
  if (added > 0 || failed || hasIssues) {
    cancelRecoveryDecrypt(parsed);
    clearRecoveryResult(parsed);
  }
  if (added > 0 && !hasIssues) parsed.payloadText = "";
  parsed.isAddingFrames = true;
  const requestId = parsed.revision + 1;
  parsed.frameRequestId = requestId;
  const status = collectionStatus(added, failed || hasIssues, counts, before);
  setStatus(parsed, "frameStatus", status.lines, status.type);
  dispatchPatch(dispatch, getState, parsed);
  // Collection verification owns the document and shard records. A later collection
  // verifies the latest records, so an older snapshot never needs to be merged into it.
  const run = collectionQueue.then(() => finishCollection(dispatch, getState, requestId));
  collectionQueue = run.catch(() => {});
  try {
    await run;
  } finally {
    if (getState().frameRequestId === requestId) {
      dispatchPatch(dispatch, getState, { isAddingFrames: false });
    }
  }
}

async function finishCollection(dispatch, getState, requestId) {
  const base = getState();
  if (base.frameRequestId !== requestId) return;
  const work = cloneState(base);
  await updateAuthStatus(work);
  syncCollectedCiphertext(work);
  await verifyAndRecoverShardSecret(work);
  const current = getState();
  if (
    current.frameRequestId !== requestId ||
    current.documents !== base.documents ||
    current.shardSets !== base.shardSets
  )
    return;

  const patch = {
    documents: work.documents,
    shardSets: work.shardSets,
    activeShardSetKey: work.activeShardSetKey,
    recoveredShardSecret: work.recoveredShardSecret,
    shardStatus: work.shardStatus,
  };
  // A user-entered passphrase always wins over a recovery that finished later.
  if (current.agePassphrase === base.agePassphrase && work.agePassphrase !== base.agePassphrase) {
    cancelRecoveryDecrypt(patch, current);
    clearRecoveryResult(patch);
    patch.agePassphrase = work.agePassphrase;
  }
  dispatchPatch(dispatch, getState, patch);
}

function parseTextWithErrors(state, text) {
  try {
    return { added: parsePages(state, text), failed: false };
  } catch {
    if (text.trim()) bumpError(state, "errors");
    return { added: 0, failed: Boolean(text.trim()) };
  }
}

async function verifyAndRecoverShardSecret(work, baseStatusLines = [], baseStatusType = "") {
  const signatureLines = [];
  let signatureType = "";
  try {
    const result = await verifyCollectedShardSignatures(work);
    if (result.invalid) {
      signatureLines.push(
        `Could not verify ${result.invalid} recovery ${result.invalid === 1 ? "sheet" : "sheets"}. Use another copy; these were not used.`,
      );
      signatureType = "warn";
    }
  } catch {
    signatureLines.push(
      "The kit could not check the recovery sheets' signatures. Try another browser.",
    );
    signatureType = "warn";
  }

  const combinedLines = [...baseStatusLines, ...signatureLines];
  const previousShardStatus = work.shardStatus;
  const recovered = autoRecoverShardSecret(work, combinedLines);
  if (!recovered && work.shardStatus === previousShardStatus && combinedLines.length) {
    setStatus(work, "shardStatus", combinedLines, signatureType || baseStatusType);
  }
  if (recovered && (signatureType || baseStatusType)) {
    work.shardStatus.type = baseStatusType || signatureType;
  }
}

export function updateField(dispatch, getState, key, value) {
  const current = getState();
  const patch = { [key]: value };
  if (RECOVERY_INPUT_FIELDS.has(key) && current[key] !== value) {
    clearRecoveryResult(patch);
  }
  if (current.isDecrypting && RECOVERY_INPUT_FIELDS.has(key)) {
    cancelRecoveryDecrypt(patch, current);
  }
  dispatchPatch(dispatch, getState, patch);
}

export function resetAll(dispatch) {
  cancelActiveDecryptWork();
  dispatch({ type: "RESET" });
}

function cancelRecoveryDecrypt(patch, current = patch) {
  if (!current.isDecrypting) return;
  cancelActiveDecryptWork();
  patch.isDecrypting = false;
  patch.decryptRequestId = current.decryptRequestId + 1;
}
