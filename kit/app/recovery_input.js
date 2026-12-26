/* Copyright (C) 2026 Alex Stoyanov. SPDX-License-Identifier: GPL-3.0-or-later */
import { RecoveryError } from "../lib/errors.js";
import { inspectExtensionTarget } from "./extensions/target.js";
import { inspectCollectedDocuments } from "./frames_cipher.js";

// Both the button state and the action use this assessment. The recovery engine
// independently verifies the selected documents and their signatures.
export function inspectRecoveryInput(state, targetValue = state.extensionTargetText) {
  const target = inspectExtensionTarget(
    targetValue,
    state.expectedHeadDocHashText,
    state.freshnessUnknownAcknowledged,
  );
  const allowPartial = target.target !== null && target.target.kind !== "latest";
  const collectionOptions = { allowIncomplete: allowPartial, allowAuthOnly: allowPartial };
  const collection = inspectCollectedDocuments(state, collectionOptions);
  const error = !state.agePassphrase
    ? new RecoveryError("PASSPHRASE_REQUIRED", "Enter your passphrase.")
    : target.target === null
      ? target.error
      : (collection.error ?? target.error);
  return { target: target.target, collection, collectionOptions, error, decision: target.decision };
}
