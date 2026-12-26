/* Copyright (C) 2026 Alex Stoyanov. SPDX-License-Identifier: GPL-3.0-or-later */
import assert from "node:assert/strict";
import { Packer } from "roadroller";
import { minify } from "terser";
import { decodePackedKit } from "./decode_packed_kit.mjs";

// Settings that suit both variants. See docs/release_files.md for retuning; ordinary builds
// must not rerun the random parameter search.
const PACKING_SETTINGS = {
  maxMemoryMB: 64,
  allowFreeVars: true,
  dynamicModels: 0,
  modelMaxCount: 4,
  precision: 15,
  recipLearningRate: 1500,
  modelRecipBaseCount: 21,
  sparseSelectors: [0, 1, 2, 3, 6, 7, 13, 21, 25, 42, 57, 86, 325, 402],
};
const KIT_PAGE =
  /^<!doctype html><html lang="en">([\s\S]*?)<script>([\s\S]*)<\/script><\/body><\/html>\s*$/i;

export async function packKitHtml(html) {
  const source = kitScript(html);
  const packer = new Packer([{ data: source, type: "js", action: "write" }], PACKING_SETTINGS);
  const { firstLine, secondLine } = packer.makeDecoder();
  const decoder = firstLine + secondLine;
  const worker = `const document={write:script=>postMessage(script)};${decoder}`;
  const unpacked = await decodePackedKit(worker);
  // Roadroller can only add spaces between tokens, so compare the programs, not their text.
  assert.equal(
    await normalizedScript(unpacked),
    await normalizedScript(source),
    "Packed kit must reproduce the complete application exactly",
  );
  assert.ok(!unpacked.includes("</script"), "Kit script would end its own script element");
  // Only the small loader runs on the page. Termination releases the decoder's model
  // arrays before recovery starts; the recovery app receives its original script.
  const loader = await minify(`(${openPackedKit.toString()})()`, {
    format: { inline_script: true },
  });
  const packed = `<!doctype html><html><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>Ethernity Recovery Kit</title></head><body><style>body{font:16px/1.5 system-ui;max-width:38rem;margin:3rem auto;padding:0 1rem}</style><h1>Opening recovery kit</h1><p id=status role=status>Unpacking the app. This can take a few seconds on a slower computer.</p><script id=packed type=text/plain>${worker.replaceAll("</script", "<\\/script")}</script><script>${loader.code}</script></body></html>`;
  assert.ok(Buffer.byteLength(packed) <= 1000000, "Packed kit exceeds the printed assembler limit");
  return packed;
}

// Roadroller models JavaScript better than HTML, so the page travels as a string that the
// script puts back. The recovery worker runs the same script without a document.
export function kitScript(html) {
  const [, page, app] = html.match(KIT_PAGE) ?? [];
  assert.ok(page && app, "Kit page must end with its only script");
  const text = page.replace(/[\\']/g, "\\$&").replaceAll("\n", "\\n");
  return `typeof document<"u"&&(document.documentElement.innerHTML='${text}');${app}`;
}

async function normalizedScript(source) {
  const { code } = await minify(source, { compress: false, mangle: false });
  return code;
}

// Serialized into the generated file; do not capture build-time variables.
function openPackedKit() {
  let worker;
  let url;
  const fail = () => {
    worker?.terminate();
    if (url) URL.revokeObjectURL(url);
    document.getElementById("status").textContent =
      "Could not open the kit. Reopen this file or try another supported browser.";
  };
  try {
    const source = document.getElementById("packed");
    url = URL.createObjectURL(new Blob([source.textContent], { type: "text/javascript" }));
    source.remove();
    worker = new Worker(url);
    worker.onerror = fail;
    worker.onmessage = (event) => {
      worker.terminate();
      URL.revokeObjectURL(url);
      document.open();
      document.write(`<!doctype html><html lang=en><script>${event.data}</script>`);
      document.close();
    };
  } catch {
    fail();
  }
}
