import { writeFile } from "node:fs/promises";
import { resolve } from "node:path";
import { build } from "esbuild";
import { kitDir } from "./support.mjs";

export async function prepareUiLifecycle(workDir) {
  const result = await build({
    entryPoints: [resolve(kitDir, "tests", "browser_ui_entry.mjs")],
    bundle: true,
    format: "iife",
    platform: "browser",
    target: "es2020",
    minify: true,
    write: false,
  });
  const htmlPath = resolve(workDir, "ui.html");
  await writeFile(
    htmlPath,
    `<!doctype html><body>waiting<script>${result.outputFiles[0].text}</script></body>`,
  );
  return htmlPath;
}
