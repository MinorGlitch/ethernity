/* Copyright (C) 2026 Alex Stoyanov. SPDX-License-Identifier: GPL-3.0-or-later */
import { SCANNER_ENABLED } from "#kit-scanner";
import { formatBytes } from "../format.js";
import { selectActionState, selectOutputSummary, selectProgress } from "../state/selectors.js";

function element(tag, text = "", className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}

export function createView(root, downloadFile) {
  // Authored markup only. Recovery data is assigned through textContent/value below.
  root.innerHTML = `<main id="offline-guard"><h1 id="offline-guard-title">Go offline first</h1>
    <p>Turn off Wi-Fi and mobile data, and unplug any network cable. This page continues by itself.</p>
    <button id="use-online">Use while online</button></main>
    <main id="workspace" hidden><header><h1>Recovery Kit</h1><button id="reset">Start over</button></header>
    <section><h2>1. Add your pages</h2>
      <label for="payload-text">${SCANNER_ENABLED ? "Scan or paste" : "Paste or type"} your backup pages and recovery sheets, in any order.</label>
      <textarea id="payload-text" rows="7" spellcheck="false" autocomplete="off" autocapitalize="off"></textarea>
      <div class="row"><button id="add">Add</button>${SCANNER_ENABLED ? '<div id="scanner"></div>' : ""}</div>
      <div id="progress"></div><div id="page-status" role="status"></div><output id="secret"></output></section>
    <div><section><h2>2. Unlock</h2>
      <label for="passphrase">Passphrase. Your recovery sheets fill this in.</label>
      <input id="passphrase" spellcheck="false" autocomplete="off" autocapitalize="off">
      <label class="row"><input id="freshness" type="checkbox"> I understand these pages may not include the newest update.</label>
      <details><summary>Choose a version or check a fingerprint</summary>
        <label for="version">Version: latest, root (the original), an update number or a fingerprint</label><input id="version">
        <label for="fingerprint">Expected fingerprint, from a record you kept separately</label><input id="fingerprint"></details>
      <button id="decrypt">Unlock</button><div id="decrypt-status" role="status"></div></section>
    <section id="files" hidden><h2>3. Save your files</h2><p id="summary"></p><ul></ul>
      <button id="download-zip" class="next">Download all as ZIP</button><div id="zip-status" role="status"></div></section></div></main>`;
  const get = (id) => root.querySelector(`#${id}`);
  let previous = {};
  let previousWaiting = "";

  function showStatus(id, ...statuses) {
    get(id).replaceChildren(
      ...statuses.flatMap(({ lines, type }) => lines.map((line) => element("p", line, type))),
    );
  }

  function update(state) {
    const actions = selectActionState(state);
    for (const [id, key] of [
      ["payload-text", "payloadText"],
      ["passphrase", "agePassphrase"],
      ["version", "extensionTargetText"],
      ["fingerprint", "expectedHeadDocHashText"],
    ]) {
      // Assigning the same value would move the caret.
      if (get(id).value !== state[key]) get(id).value = state[key];
    }
    get("freshness").checked = state.freshnessUnknownAcknowledged;
    const { rows, complete, secret } = selectProgress(state);
    if (state.documents !== previous.documents || state.shardSets !== previous.shardSets) {
      get("progress").replaceChildren(
        ...rows.map(({ label, parts, note }) => {
          const row = element("div", label, "row");
          const squares = element("span");
          squares.append(...parts.map((added) => element("i", "", added ? "on" : "")));
          row.append(squares, element("small", note));
          return row;
        }),
      );
    }
    get("secret").textContent = secret;
    if (state.frameStatus !== previous.frameStatus || state.shardStatus !== previous.shardStatus) {
      showStatus("page-status", state.frameStatus, state.shardStatus);
    }
    // With all pages added, say what still keeps the button disabled.
    const waiting = complete && !state.decryptStatus.lines.length && actions.decryptDisabledReason;
    if (state.decryptStatus !== previous.decryptStatus || waiting !== previousWaiting) {
      showStatus("decrypt-status", waiting ? { lines: [waiting] } : state.decryptStatus);
      previousWaiting = waiting;
    }
    if (state.extractStatus !== previous.extractStatus) {
      showStatus("zip-status", state.extractStatus);
    }
    get("decrypt").disabled = !actions.canDecryptCiphertext || state.isDecrypting;
    // Only the button for the next thing to do is filled.
    get("add").className = complete && !state.payloadText ? "" : "next";
    get("decrypt").className = complete && !actions.hasOutput ? "next" : "";
    get("files").hidden = !actions.hasOutput;
    if (state.extractedFiles !== previous.extractedFiles) {
      get("summary").textContent = selectOutputSummary(state);
      root.querySelector("ul").replaceChildren(
        ...state.extractedFiles.map((file, index) => {
          const row = element("li");
          const name = element("button", file.path);
          name.onclick = () => downloadFile(index);
          row.append(name, element("small", formatBytes(file.data.length)));
          return row;
        }),
      );
    }
    previous = state;
  }
  function lock(locked) {
    get("offline-guard").hidden = !locked;
    get("workspace").hidden = locked;
  }
  return { get, update, lock };
}
