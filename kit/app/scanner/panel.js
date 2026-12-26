/* Copyright (C) 2026 Alex Stoyanov. SPDX-License-Identifier: GPL-3.0-or-later */
import { createCamera } from "./camera.js";

export const SCANNER_ENABLED = true;

export function createScanner(panel, onPayload) {
  panel.innerHTML = `<button>Scan QR</button><video muted playsinline hidden></video><p role="status"></p>`;
  const [button, video, status] = panel.children;
  video.muted = true;
  let active = false;
  const camera = createCamera(video, onPayload, (state) => {
    active = state.active;
    panel.className = active ? "scanning" : "";
    video.hidden = !active;
    button.disabled = !state.supported.ok;
    button.textContent = active ? "Stop" : "Scan QR";
    status.textContent =
      state.status ||
      state.supported.reason ||
      (state.scanCount ? `Scanned: ${state.scanCount}` : "");
  });
  button.onclick = () => (active ? camera.stop() : camera.start());
  return camera;
}
