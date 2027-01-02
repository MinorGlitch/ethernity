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

import { activeShardSetRecord } from "../shard_store.js";
import { formatBytes } from "../format.js";
import { SHARD_KEY_SIGNING_SEED } from "../constants.js";
import { inspectRecoveryInput } from "../recovery_input.js";
import { recoveryErrorMessage } from "../recovery_messages.js";

// Every part of every backup and sheet set, as filled or empty squares.
export function selectProgress(state) {
  const documents = Array.from(state.documents.values()).filter((record) => record.total !== null);
  const sets = Array.from(state.shardSets.values());
  const missing = ({ total, mainFrames }) => total - mainFrames.size;
  const rows = [
    ...documents.map((record) => ({
      label: documents.length > 1 ? `Backup ${record.docIdHex.slice(0, 8)}` : "Backup",
      parts: Array.from({ length: record.total }, (_, index) => record.mainFrames.has(index)),
      note: missing(record) ? `${missing(record)} missing` : "Complete",
    })),
    ...sets.map(({ keyType, threshold, shardFrames }) => ({
      label: keyType === SHARD_KEY_SIGNING_SEED ? "Signing key sheets" : "Passphrase sheets",
      parts: Array.from({ length: threshold }, (_, index) => index < shardFrames.size),
      note: `${shardFrames.size} of ${threshold} needed`,
    })),
  ];
  const signing = activeShardSetRecord(state)?.keyType === SHARD_KEY_SIGNING_SEED;
  return {
    rows,
    // A typed passphrase makes the sheets that are still missing unnecessary.
    complete:
      documents.length > 0 &&
      !documents.some(missing) &&
      (Boolean(state.agePassphrase) ||
        !sets.some(({ threshold, shardFrames }) => shardFrames.size < threshold)),
    secret:
      state.recoveredShardSecret &&
      (signing || (state.agePassphrase && state.agePassphrase !== state.recoveredShardSecret))
        ? `Recovered ${signing ? "signing key" : "passphrase"}: ${state.recoveredShardSecret}`
        : "",
  };
}

export function selectOutputSummary(state) {
  const count = state.extractedFiles.length;
  const totalBytes = state.extractedFiles.reduce((sum, file) => sum + file.data.length, 0);
  return count ? `${count} ${count === 1 ? "file" : "files"} | ${formatBytes(totalBytes)}` : "";
}

export function selectActionState(state) {
  const recovery = inspectRecoveryInput(state);
  return {
    canDecryptCiphertext: recovery.error === null,
    decryptDisabledReason: recovery.error ? recoveryErrorMessage(recovery.error) : "",
    hasOutput: state.extractedFiles.length > 0,
  };
}
