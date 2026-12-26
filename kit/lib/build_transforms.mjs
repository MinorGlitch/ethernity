/* Copyright (C) 2026 Alex Stoyanov. SPDX-License-Identifier: GPL-3.0-or-later */
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { runInNewContext } from "node:vm";
import { recoveryErrors } from "../app/recovery_messages.js";

// Size reductions applied to a kit build. Each one keeps the behavior of the code it
// rewrites and stops the build when its input no longer has the expected shape.

const NOBLE_SOURCE = /[\\/]@noble[\\/][^\\/]+[\\/][^\\/]+\.js$/;
const KIT_SOURCE = /[\\/]kit[\\/](?:app|lib)[\\/].+\.js$/;
// frames_cipher.js writes messages that the page shows, gzip.js compares its messages, and
// kit_metadata.js explains in the console why a page did not open.
const READ_ERROR_TEXT = /[\\/](?:frames_cipher|gzip|kit_metadata)\.js$/;
const JSQR_SCANNER_SOURCE = /[\\/]jsqr[\\/]dist[\\/]esm[\\/]scanner-[^\\/]+\.js$/;

export function kitTransformPlugin({ scanner = false } = {}) {
  return {
    name: "kit-transforms",
    setup(build) {
      const unused = new Set();
      const transformed = (label, filter, transform) => {
        unused.add(label);
        build.onLoad({ filter }, async ({ path }) => {
          const source = await readFile(path, "utf8");
          const contents = transform(source, path);
          if (contents !== source) unused.delete(label);
          return { contents, loader: "js" };
        });
      };
      transformed("noble error text", NOBLE_SOURCE, stripInternalErrorText);
      transformed("kit error text", KIT_SOURCE, stripKitErrorText);
      if (scanner) transformed("jsQR version table", JSQR_SCANNER_SOURCE, compactQrVersionTable);
      // A dependency update can move files. Fail instead of quietly building a larger kit.
      build.onEnd(({ errors }) => {
        if (errors.length || !unused.size) return null;
        return { errors: [{ text: `Kit transforms did not apply: ${[...unused].join(", ")}` }] };
      });
    },
  };
}

// The page shows the text in recovery_messages.js for an error that has a code there. It shows
// its own text for the plain errors of all other files, except those in READ_ERROR_TEXT.
export function stripKitErrorText(source, path) {
  const stripped = dropArguments(source, CODED_ERROR);
  return READ_ERROR_TEXT.test(path) ? stripped : stripInternalErrorText(stripped);
}

const CODED_ERROR = new RegExp(
  `\\bnew RecoveryError\\(\\s*"(?:${Object.keys(recoveryErrors).join("|")})"(?=,)`,
  "g",
);

// The kit checks its inputs before calling noble and shows its own text for any other failure,
// so users never see these messages.
// Every check still throws the same error type.
export function stripInternalErrorText(source) {
  return dropArguments(source, /\bthrow new (?:Type|Range)?Error\(|\berr\((?=['"`])/g);
}

// Keeps each call up to the end of its match and drops the arguments that follow.
function dropArguments(source, call) {
  let output = "";
  let copied = 0;
  call.lastIndex = 0;
  for (let match = call.exec(source); match; match = call.exec(source)) {
    output += source.slice(copied, call.lastIndex);
    copied = closingParenthesis(source, call.lastIndex);
    call.lastIndex = copied;
  }
  return output + source.slice(copied);
}

function closingParenthesis(source, start) {
  let depth = 1;
  for (let index = start; index < source.length; index += 1) {
    const char = source[index];
    if (char === '"' || char === "'" || char === "`") index = closingQuote(source, index);
    else if (char === "(") depth += 1;
    else if (char === ")") {
      depth -= 1;
      if (depth === 0) return index;
    }
  }
  throw new Error("Could not find the end of an error message in a crypto dependency");
}

function closingQuote(source, start) {
  for (let index = start + 1; index < source.length; index += 1) {
    if (source[index] === "\\") index += 1;
    else if (source[index] === source[start]) return index;
  }
  throw new Error("Could not find the end of a string in a crypto dependency");
}

const VERSION_TABLE_START = "const VERSIONS = [";
const VERSION_TABLE_END = "\n];";
const DIGITS =
  "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz!#$%&()*+,-./:;<=>?@[]^_{|}~";

// jsQR lists every property of all 40 QR versions. Most follow from the version number, the
// error correction size, and the block count, so the kit stores those and derives the rest.
export function compactQrVersionTable(source) {
  const start = source.indexOf(VERSION_TABLE_START);
  const end = source.indexOf(VERSION_TABLE_END, start);
  assert.ok(start >= 0 && end >= 0, "jsQR no longer contains the expected version table");
  const tableEnd = end + VERSION_TABLE_END.length;
  const original = evaluateVersions(source.slice(start, tableEnd));

  const levels = original.flatMap((version) => version.errorCorrectionLevels);
  const correction = levels.map((level) => digit(level.ecCodewordsPerBlock)).join("");
  const blocks = levels
    .map((level) => digit(level.ecBlocks.reduce((sum, block) => sum + block.numBlocks, 0)))
    .join("");
  const centers = original
    .map((version) => version.alignmentPatternCenters.map((center) => digit(center / 2)).join(""))
    .join(" ");
  const values = [DIGITS, correction, blocks, centers].map((value) => JSON.stringify(value));
  const compact = `const VERSIONS = (${expandQrVersions.toString()})(${values.join(",")});`;
  assert.deepEqual(evaluateVersions(compact), original, "Compact jsQR version table differs");
  return source.slice(0, start) + compact + source.slice(tableEnd);
}

function digit(value) {
  assert.ok(Number.isInteger(value) && value >= 0 && value < DIGITS.length, `No digit: ${value}`);
  return DIGITS[value];
}

function evaluateVersions(declaration) {
  // JSON gives both tables plain objects from this realm, so they can be compared directly.
  return JSON.parse(runInNewContext(`${declaration}JSON.stringify(VERSIONS)`));
}

// Serialized into the generated kit; do not capture build-time variables.
function expandQrVersions(digits, correction, blocks, centers) {
  return centers.split(" ").map((positions, index) => {
    const versionNumber = index + 1;
    const alignmentPatternCenters = [...positions].map((char) => digits.indexOf(char) * 2);
    const alignments = alignmentPatternCenters.length;
    let modules = (16 * versionNumber + 128) * versionNumber + 64;
    if (alignments) modules -= (25 * alignments - 10) * alignments - 55;
    let infoBits = null;
    if (versionNumber > 6) {
      modules -= 36;
      let remainder = versionNumber;
      for (let bit = 0; bit < 12; bit += 1) {
        remainder = (remainder << 1) ^ ((remainder >> 11) * 0x1f25);
      }
      infoBits = (versionNumber << 12) | remainder;
    }
    const codewords = modules >> 3;
    const errorCorrectionLevels = [0, 1, 2, 3].map((level) => {
      const ecCodewordsPerBlock = digits.indexOf(correction[index * 4 + level]);
      const count = digits.indexOf(blocks[index * 4 + level]);
      const longBlocks = codewords % count;
      const dataCodewordsPerBlock = Math.floor(codewords / count) - ecCodewordsPerBlock;
      const ecBlocks = [{ numBlocks: count - longBlocks, dataCodewordsPerBlock }];
      if (longBlocks) {
        ecBlocks.push({
          numBlocks: longBlocks,
          dataCodewordsPerBlock: dataCodewordsPerBlock + 1,
        });
      }
      return { ecCodewordsPerBlock, ecBlocks };
    });
    return { infoBits, versionNumber, alignmentPatternCenters, errorCorrectionLevels };
  });
}

// The source keeps named CSS variables. No script reads or changes them, so the generated
// page can use their values.
export function inlineCssVariables(html) {
  const values = new Map();
  const withoutDefinitions = html.replace(/(:root\s*\{)([^}]*)(\})/, (_, open, body, close) => {
    const rest = body.replace(/(--[\w-]+)\s*:\s*([^;]+);/g, (_definition, name, value) => {
      assert.ok(!values.has(name), `CSS variable is defined twice: ${name}`);
      values.set(name, value.trim());
      return "";
    });
    return open + rest + close;
  });
  const expand = (text, parents = []) =>
    text.replace(/var\((--[\w-]+)\)/g, (_, name) => {
      assert.ok(values.has(name), `CSS variable is not defined in :root: ${name}`);
      assert.ok(!parents.includes(name), `CSS variable refers to itself: ${name}`);
      return expand(values.get(name), [...parents, name]);
    });
  const output = expand(withoutDefinitions);
  assert.ok(!/var\(|--[\w-]+\s*:\s*[^;{}]+;/.test(output), "Kit page still uses a CSS variable");
  return output;
}
