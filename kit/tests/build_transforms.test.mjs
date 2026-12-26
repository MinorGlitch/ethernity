import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { runInNewContext } from "node:vm";

import { build } from "esbuild";

import {
  compactQrVersionTable,
  inlineCssVariables,
  kitTransformPlugin,
  stripInternalErrorText,
  stripKitErrorText,
} from "../lib/build_transforms.mjs";
import { recoveryErrorMessage, recoveryErrors } from "../app/recovery_messages.js";
import { RecoveryError } from "../lib/errors.js";

const modules = new URL("../node_modules/", import.meta.url);
const nobleSource = (path) => readFileSync(new URL(`@noble/${path}`, modules), "utf8");

test("stripInternalErrorText removes wording and keeps each check and error type", () => {
  assert.equal(
    stripInternalErrorText(
      `if (a) throw new TypeError(title(b) + "expected ')' or (" + typeof b); else err('no \\'x\\'' + a); done();`,
    ),
    "if (a) throw new TypeError(); else err(); done();",
  );
  assert.equal(
    // biome-ignore lint/suspicious/noTemplateCurlyInString: The input is JavaScript source.
    stripInternalErrorText("throw new RangeError(`(${size}))`); throw new Error('b');"),
    "throw new RangeError(); throw new Error();",
  );
});

test("stripInternalErrorText keeps every throw in the crypto dependencies", () => {
  const throws = (source) => source.match(/\bthrow new \w+\(|\berr\(/g).length;
  for (const path of [
    "hashes/utils.js",
    "hashes/scrypt.js",
    "ciphers/_arx.js",
    "ed25519/index.js",
  ]) {
    const source = nobleSource(path);
    const stripped = stripInternalErrorText(source);
    assert.ok(stripped.length < source.length, path);
    assert.equal(throws(stripped), throws(source), path);
  }
});

const kitDirectory = fileURLToPath(new URL("../", import.meta.url));
const kitSources = ["app", "lib"].flatMap((directory) =>
  readdirSync(new URL(`../${directory}/`, import.meta.url), { recursive: true })
    .filter((name) => name.endsWith(".js"))
    .map((name) => {
      const path = `${kitDirectory}${directory}/${name}`;
      return { path, source: readFileSync(path, "utf8") };
    }),
);

test("stripKitErrorText drops only the wording that the page replaces", () => {
  const strip = (source, name = "auth.js") => stripKitErrorText(source, `/kit/app/${name}`);
  assert.equal(
    // biome-ignore lint/suspicious/noTemplateCurlyInString: The input is JavaScript source.
    strip('throw new RecoveryError(\n  "DOCUMENT_INVALID",\n  `bad (${a})`,\n  { cause: b },\n);'),
    'throw new RecoveryError(\n  "DOCUMENT_INVALID");',
  );
  const shown = 'throw new RecoveryError("RECOVERY_TARGET_INVALID", "Choose a version.");';
  assert.equal(strip(shown), shown);
  const plain = 'throw new Error("Add the missing pages.");';
  assert.equal(strip(plain), "throw new Error();");
  assert.equal(strip(plain, "frames_cipher.js"), plain);
});

test("stripKitErrorText keeps every error and every shown message of the kit", () => {
  const errors = (source) => source.match(/\bnew (?:\w*Error)\(/g)?.length ?? 0;
  const replaced = new Set(Object.keys(recoveryErrors));
  let shown = 0;
  for (const { path, source } of kitSources) {
    const stripped = stripKitErrorText(source, path);
    assert.equal(errors(stripped), errors(source), path);
    for (const [call, code] of source.matchAll(/new RecoveryError\(\s*"(\w+)",\s*["`][^"`]+/g)) {
      if (replaced.has(code)) continue;
      assert.ok(stripped.includes(call), `${path}: ${call}`);
      shown += 1;
    }
  }
  assert.ok(shown > 10);
  const cipher = kitSources.find(({ path }) => path.endsWith("/frames_cipher.js"));
  const stripped = stripKitErrorText(cipher.source, cipher.path);
  for (const text of [
    "Add all parts of this backup before continuing.",
    "This backup is too large for the kit",
    "The document ID does not match the backup data.",
    "Add the missing pages for these documents:",
  ]) {
    assert.ok(stripped.includes(text), text);
  }
});

test("an error without wording still shows a message", () => {
  assert.equal(recoveryErrorMessage(new Error()), recoveryErrors.DOCUMENT_INVALID);
  assert.equal(recoveryErrorMessage(new RecoveryError("CANCELLED")), "Recovery cancelled.");
  assert.equal(recoveryErrorMessage(new Error("Add all parts.")), "Add all parts.");
});

test("stripInternalErrorText rejects an unfinished error call", () => {
  assert.throws(() => stripInternalErrorText("throw new Error('a'"), /end of an error message/);
  assert.throws(() => stripInternalErrorText("throw new Error('a"), /end of a string/);
});

function jsQrScannerSource() {
  const directory = new URL("jsqr/dist/esm/", modules);
  const name = readdirSync(directory).find((entry) => /^scanner-.*\.js$/.test(entry));
  return readFileSync(new URL(name, directory), "utf8");
}

function versionTable(source) {
  const start = source.indexOf("const VERSIONS = ");
  const end = source.indexOf("\nfunction ", start);
  return JSON.parse(runInNewContext(`${source.slice(start, end)}\nJSON.stringify(VERSIONS)`));
}

test("compactQrVersionTable reproduces all 40 installed jsQR versions", () => {
  const source = jsQrScannerSource();
  const compact = compactQrVersionTable(source);
  const versions = versionTable(compact);
  assert.equal(versions.length, 40);
  assert.deepEqual(versions, versionTable(source));
  assert.ok(compact.length < source.length - 20_000);
});

test("compactQrVersionTable rejects a table it cannot reproduce", () => {
  const source = jsQrScannerSource();
  assert.throws(() => compactQrVersionTable("const OTHER = [];"), /expected version table/);
  const changed = source.replace("dataCodewordsPerBlock: 19 ", "dataCodewordsPerBlock: 18 ");
  assert.notEqual(changed, source);
  assert.throws(() => compactQrVersionTable(changed), /version table differs/);
});

test("inlineCssVariables resolves nested values and removes the definitions", () => {
  assert.equal(
    inlineCssVariables(
      ":root { color-scheme: light; --size: 4px; --edge: var(--size) solid; } p { border: var(--edge); }",
    ).replace(/\s+/g, " "),
    ":root { color-scheme: light; } p { border: 4px solid; }",
  );
});

test("inlineCssVariables rejects variables with no single fixed value", () => {
  assert.throws(() => inlineCssVariables(":root { } p { color: var(--ink); }"), /not defined/);
  assert.throws(() => inlineCssVariables(":root { --a: 1; --a: 2; }"), /defined twice/);
  assert.throws(() => inlineCssVariables(":root { --a: var(--a); } p { x: var(--a); }"), /itself/);
  assert.throws(() => inlineCssVariables(":root { } p { --a: 1px; }"), /still uses/);
});

test("the kit page contains only variables that can be inlined", () => {
  const page = readFileSync(new URL("../recovery_kit.html", import.meta.url), "utf8");
  assert.doesNotMatch(inlineCssVariables(page), /var\(/);
});

test("kitTransformPlugin fails a build when a transform matches nothing", async () => {
  await assert.rejects(
    build({
      stdin: { contents: "export {};", resolveDir: fileURLToPath(modules) },
      write: false,
      logLevel: "silent",
      plugins: [kitTransformPlugin({ scanner: true })],
    }),
    /did not apply: noble error text, kit error text, jsQR version table/,
  );
});
