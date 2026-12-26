/* Copyright (C) 2026 Alex Stoyanov. SPDX-License-Identifier: GPL-3.0-or-later */
import { addPages, resetAll, updateField } from "./actions_collect.js";
import { downloadExtract, downloadZip } from "./actions_export.js";
import { cancelActiveDecryptWork, decryptCiphertext } from "./actions_recover.js";
import { createInitialState } from "./state/initial.js";
import { reducer } from "./state/reducer.js";
import { createScanner, SCANNER_ENABLED } from "#kit-scanner";
import { createView } from "./ui/view.js";

export function mountApp(root) {
  let state = createInitialState();
  let allowOnline = false;
  let disposed = false;
  const getState = () => state;
  const view = createView(root, (index) => downloadExtract(dispatch, getState, index));
  function dispatch(action) {
    if (disposed) return;
    state = reducer(state, action);
    view.update(state);
  }
  const scanner = SCANNER_ENABLED
    ? createScanner(view.get("scanner"), (payload) => addPages(dispatch, getState, payload))
    : null;
  const stopScanner = () => scanner?.stop();
  for (const [id, key] of [
    ["payload-text", "payloadText"],
    ["passphrase", "agePassphrase"],
    ["version", "extensionTargetText"],
    ["fingerprint", "expectedHeadDocHashText"],
  ]) {
    view.get(id).oninput = (event) => updateField(dispatch, getState, key, event.target.value);
  }
  view.get("freshness").onchange = (event) =>
    updateField(dispatch, getState, "freshnessUnknownAcknowledged", event.target.checked);
  view.get("add").onclick = () => addPages(dispatch, getState);
  view.get("decrypt").onclick = () => decryptCiphertext(dispatch, getState);
  view.get("download-zip").onclick = () => downloadZip(dispatch, getState);
  view.get("reset").onclick = () => {
    stopScanner();
    resetAll(dispatch);
  };
  function syncNetwork() {
    if (!navigator.onLine) allowOnline = false;
    const locked = navigator.onLine && !allowOnline;
    if (locked) stopScanner();
    view.lock(locked);
  }
  view.get("use-online").onclick = () => {
    allowOnline = true;
    syncNetwork();
  };
  window.addEventListener("online", syncNetwork);
  window.addEventListener("offline", syncNetwork);
  window.addEventListener("pagehide", stopScanner);
  view.update(state);
  syncNetwork();
  return function dispose() {
    disposed = true;
    cancelActiveDecryptWork();
    window.removeEventListener("online", syncNetwork);
    window.removeEventListener("offline", syncNetwork);
    window.removeEventListener("pagehide", stopScanner);
    scanner?.dispose();
    root.replaceChildren();
  };
}
