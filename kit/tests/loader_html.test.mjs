import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

import { unpackKitHtml } from "./unpack_kit_test_helpers.mjs";

import { buildCompressedLoaderHtml } from "../lib/loader_html.js";

const BASE91_ALPHABET =
  'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789!#$%&()*+,./:;<=>?@[]^_`{|}~"';

function extractLoaderScript(html) {
  const match = html.match(/<script>([\s\S]*)<\/script>/);
  assert.ok(match);
  return match[1];
}

async function runLoader(html, window = { DecompressionStream }) {
  const written = [];
  const document = {
    open() {
      written.length = 0;
    },
    write(value) {
      written.push(value);
    },
    close() {},
  };

  await vm.runInNewContext(extractLoaderScript(html), {
    Blob,
    Response,
    Uint8Array,
    document,
    window,
    ...window,
  });

  return written.join("");
}

test("buildCompressedLoaderHtml renders fallback content when DecompressionStream is unavailable", async () => {
  const html = buildCompressedLoaderHtml({
    payloadBase91Safe: "abc123",
    alphabet: "abc123",
  });
  const output = await runLoader(html, {});
  assert.match(output, /Recovery kit cannot open here/);
  assert.match(output, /DecompressionStream is unavailable/);
});

test("buildCompressedLoaderHtml rejects missing loader payload inputs", () => {
  assert.throws(
    () => buildCompressedLoaderHtml({ alphabet: BASE91_ALPHABET }),
    /payloadBase91Safe must be a non-empty string/,
  );
  assert.throws(
    () => buildCompressedLoaderHtml({ payloadBase91Safe: "abc123" }),
    /alphabet must be a non-empty string/,
  );
});

test("buildCompressedLoaderHtml decodes and renders gzip payload", async () => {
  const sourceHtml = "<!doctype html><p>ok</p>";
  // Fixed gzip + basE91 vector for sourceHtml, independent of the current encoder.
  const payloadBase91Safe = 'af)AAAAAAAR*p5c0CO_5|B"d$YRoCj12~;TWaT:QiKv(ZK6<UEAAAA';
  const html = buildCompressedLoaderHtml({
    payloadBase91Safe,
    alphabet: BASE91_ALPHABET,
  });
  assert.match(html, /name="ethernity-kit-compression" content="gzip"/);
  assert.equal(await runLoader(html), sourceHtml);
});

test("generated recovery kit bundles decode to extension-capable UI", async () => {
  const bundlePaths = [
    "../../src/ethernity/resources/kit/recovery_kit.bundle.html",
    "../../src/ethernity/resources/kit/recovery_kit.scanner.bundle.html",
  ];

  for (const bundlePath of bundlePaths) {
    const html = await readFile(new URL(bundlePath, import.meta.url), "utf8");
    assert.match(html, /name="ethernity-kit-compression" content="gzip"/);
    const decoded = await unpackKitHtml(await runLoader(html));
    assert.match(decoded, /your backup pages and recovery sheets, in any order/);
    assert.match(decoded, /Version: latest, root \(the original\)/);
    assert.match(decoded, /Expected fingerprint/);
    assert.match(decoded, /I understand these pages may not include the newest update./);
  }
});
