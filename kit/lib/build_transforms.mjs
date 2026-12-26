/* Copyright (C) 2026 Alex Stoyanov. SPDX-License-Identifier: GPL-3.0-or-later */
import { readFile } from "node:fs/promises";
import { recoveryErrors } from "../app/recovery_messages.js";

// Size reductions applied to a kit build. Each one keeps the behavior of the code it
// rewrites and stops the build when its input no longer has the expected shape.

const NOBLE_SOURCE = /[\\/]@noble[\\/][^\\/]+[\\/][^\\/]+\.js$/;
const KIT_SOURCE = /[\\/]kit[\\/](?:app|lib)[\\/].+\.js$/;
// frames_cipher.js writes messages that the page shows, gzip.js compares its messages, and
// kit_metadata.js explains in the console why a page did not open.
const READ_ERROR_TEXT = /[\\/](?:frames_cipher|gzip|kit_metadata)\.js$/;

export function kitTransformPlugin() {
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
