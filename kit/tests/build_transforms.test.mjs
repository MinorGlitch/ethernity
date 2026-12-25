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
} from "../lib/build_transforms.mjs";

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

test("stripInternalErrorText keeps errors that damaged backups can show", () => {
  const source = nobleSource("ciphers/chacha.js") + nobleSource("ciphers/utils.js");
  const stripped = stripInternalErrorText(source);
  assert.match(stripped, /throw new Error\('invalid tag'\)/);
  assert.match(stripped, /throw new Error\('"ciphertext" expected length/);
  assert.doesNotMatch(stripped, /hash was destroyed/);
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
    /did not apply: noble error text, jsQR version table/,
  );
});
