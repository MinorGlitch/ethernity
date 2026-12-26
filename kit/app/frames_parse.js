/*
 * Copyright (C) 2026 Alex Stoyanov
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation; either version 3 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License along with this program.
 * If not, see <https://www.gnu.org/licenses/>.
 */

import { decodePayloadString, decodeZBase32, filterZBase32Lines } from "../lib/encoding.js";
import {
  MAX_FALLBACK_LINES,
  MAX_FALLBACK_NORMALIZED_CHARS,
  MAX_RECOVERY_TEXT_BYTES,
} from "./constants.js";
import { addFrame } from "./frames_apply.js";
import { decodeFrame } from "./frames_protocol.js";
import { bumpError } from "./state/initial.js";

function getScannedText(input) {
  if (typeof input === "string") return input;
  if (input && typeof input === "object" && typeof input.text === "string") {
    return input.text;
  }
  return "";
}

function getScannedBytes(input) {
  if (!input || typeof input !== "object" || input instanceof Uint8Array) {
    return null;
  }
  const { bytes } = input;
  if (!bytes) return null;
  if (bytes instanceof Uint8Array) return bytes;
  try {
    return Uint8Array.from(bytes);
  } catch {
    return null;
  }
}

function nonEmptyLines(text) {
  return text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}

function normalizeMarkerLine(line) {
  return line
    .trim()
    .replace(/^[=:\-\s]+|[=:\-\s]+$/g, "")
    .toLowerCase();
}

// Printed heading above recovery text, and the kind of text that follows it.
const SECTIONS = new Map([
  ["main frame", "main"],
  ["auth frame", "auth"],
  ["key frame", "shard"],
  ["shard frame", "shard"],
  ["shard payload", "shard"],
]);

export function detectSection(line) {
  return SECTIONS.get(normalizeMarkerLine(line)) ?? null;
}

function decodePayloadLines(lines) {
  try {
    return lines.map((line) => decodeFrame(decodePayloadString(line)));
  } catch {
    return null;
  }
}

function enforceFallbackLimits(lines, label) {
  if (lines.length > MAX_FALLBACK_LINES) {
    throw new Error(
      `${label} fallback exceeds MAX_FALLBACK_LINES (${MAX_FALLBACK_LINES}): ${lines.length} lines`,
    );
  }
  const normalizedChars = lines.join("").replace(/[\s-]/g, "").length;
  if (normalizedChars > MAX_FALLBACK_NORMALIZED_CHARS) {
    throw new Error(
      `${label} fallback exceeds MAX_FALLBACK_NORMALIZED_CHARS (${MAX_FALLBACK_NORMALIZED_CHARS}): ${normalizedChars} chars`,
    );
  }
}

function looksLikeFallback(lines) {
  try {
    // Labels and icons copied onto their own lines leave nothing after filtering.
    return filterZBase32Lines(lines.join("\n")).length > 0;
  } catch {
    return false;
  }
}

function decodeFallbackLines(lines, label) {
  const filtered = filterZBase32Lines(lines.join("\n"));
  if (!filtered.length) throw new Error("no fallback lines found");
  enforceFallbackLimits(filtered, label);
  return decodeFrame(decodeZBase32(filtered.join("")));
}

function splitSections(lines) {
  const sections = [];
  for (const line of lines) {
    const kind = detectSection(line);
    if (kind) sections.push({ kind, lines: [] });
    else if (sections.length) sections.at(-1).lines.push(line);
    else throw new Error("unexpected content before the first marked fallback section");
  }
  return sections;
}

// Each heading normally starts one frame. A frame can also continue under a repeated heading,
// so text that is not a whole frame yet is joined with the next section of the same kind.
function decodeSections(state, lines) {
  const frames = [];
  const unread = new Map();
  for (const { kind, lines: added } of splitSections(lines)) {
    if (!added.length) continue;
    const text = [...(unread.get(kind)?.text ?? []), ...added];
    try {
      frames.push(decodeFallbackLines(text, kind));
      unread.delete(kind);
    } catch (error) {
      unread.set(kind, { text, error });
    }
  }
  if (!frames.length && !unread.size) throw new Error("no fallback lines found");
  for (const [kind, { error }] of unread) if (kind !== "auth") throw error;
  // Recovery can continue without AUTH, but its status must say that AUTH was not read.
  if (unread.size) state.authParseErrors += 1;
  return frames;
}

function decodePages(state, lines) {
  if (lines.some(detectSection)) return decodeSections(state, lines);
  const frames = decodePayloadLines(lines);
  if (frames) return frames;
  if (!looksLikeFallback(lines)) {
    throw new Error("input is neither valid QR payloads nor valid fallback text");
  }
  return [decodeFallbackLines(lines, "main")];
}

function addDecodedFrame(state, frame) {
  try {
    return addFrame(state, frame) ? 1 : 0;
  } catch {
    bumpError(state, "errors");
    return 0;
  }
}

// One paste can hold backup pages and recovery sheets in any order. Everything is decoded
// before anything is added, so text that cannot be read leaves the collected pages unchanged.
export function parsePages(state, text) {
  const textBytes = new TextEncoder().encode(text).length;
  if (textBytes > MAX_RECOVERY_TEXT_BYTES) {
    throw new Error(
      `recovery text exceeds MAX_RECOVERY_TEXT_BYTES (${MAX_RECOVERY_TEXT_BYTES}): ${textBytes} bytes`,
    );
  }
  const lines = nonEmptyLines(text);
  if (!lines.length) throw new Error("no input lines found");
  let added = 0;
  for (const frame of decodePages(state, lines)) added += addDecodedFrame(state, frame);
  return added;
}

export function parseScannedPage(state, scanned) {
  const bytes = getScannedBytes(scanned);
  if (bytes?.length) {
    try {
      return addDecodedFrame(state, decodeFrame(bytes));
    } catch {
      // Some scanners return the ASCII bytes of a text-encoded QR.
    }
  }
  try {
    return parsePages(state, getScannedText(scanned));
  } catch {
    bumpError(state, "errors");
    return 0;
  }
}
