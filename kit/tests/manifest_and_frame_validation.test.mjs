import assert from "node:assert/strict";
import test from "node:test";
import { gzipSync } from "node:zlib";

import { sha256 } from "@noble/hashes/sha2.js";

import { extractFiles } from "../app/backup_document.js";
import {
  DOCUMENT_MAGIC,
  LEGACY_BACKUP_DOCUMENT_VERSION,
  DOCUMENT_VERSION,
  DOCUMENT_KIND_BACKUP,
  MAX_DECOMPRESSED_PAYLOAD_BYTES,
} from "../app/constants.js";
import { encodeCbor } from "../lib/cbor.js";
import { concatBytes, encodeUvarint } from "./protocol_test_data.mjs";

function buildBackupDocument(manifest, payload, version) {
  return buildDocumentBytes(encodeCbor(manifest), payload, version);
}

function buildDocumentBytes(manifestBytes, payload, version = LEGACY_BACKUP_DOCUMENT_VERSION) {
  return concatBytes([
    Uint8Array.from(DOCUMENT_MAGIC),
    encodeUvarint(version),
    ...(version === DOCUMENT_VERSION ? [encodeUvarint(DOCUMENT_KIND_BACKUP)] : []),
    encodeUvarint(manifestBytes.length),
    manifestBytes,
    encodeUvarint(payload.length),
    payload,
  ]);
}

function validManifest(payload = Uint8Array.of(1)) {
  return {
    version: 1,
    created: 1_700_000_000,
    sealed: true,
    seed: null,
    input_origin: "file",
    input_roots: [],
    payload_codec: "raw",
    path_encoding: "direct",
    files: [["a.txt", payload.length, sha256(payload), null]],
  };
}

function gzipPayload(payload) {
  return new Uint8Array(gzipSync(Buffer.from(payload), { level: 9, mtime: 0 }));
}

test("manifest decoder rejects invalid stable-v1 structures", async () => {
  const payload = Uint8Array.of(1, 2, 3);
  const cases = [
    {
      name: "manifest must be map",
      document: buildBackupDocument(7, payload),
      error: /manifest must be a map/,
    },
    {
      name: "required key missing",
      document: (() => {
        const manifest = validManifest(payload);
        delete manifest.created;
        return buildBackupDocument(manifest, payload);
      })(),
      error: /manifest created is required/,
    },
    {
      name: "payload codec required",
      document: (() => {
        const manifest = validManifest(payload);
        delete manifest.payload_codec;
        return buildBackupDocument(manifest, payload);
      })(),
      error: /manifest payload_codec is required/,
    },
    {
      name: "version type",
      document: buildBackupDocument({ ...validManifest(payload), version: "1" }, payload),
      error: /manifest version must be an int/,
    },
    {
      name: "unsupported version",
      document: buildBackupDocument({ ...validManifest(payload), version: 9 }, payload),
      error: /unsupported manifest version/,
    },
    {
      name: "created type",
      document: buildBackupDocument({ ...validManifest(payload), created: "now" }, payload),
      error: /manifest created must be a number/,
    },
    {
      name: "sealed seed mismatch",
      document: buildBackupDocument(
        { ...validManifest(payload), seed: new Uint8Array(32) },
        payload,
      ),
      error: /seed must be null for sealed manifests/,
    },
    {
      name: "unsealed missing seed",
      document: buildBackupDocument(
        { ...validManifest(payload), sealed: false, seed: null },
        payload,
      ),
      error: /seed must be 32 bytes for unsealed manifests/,
    },
    {
      name: "input origin invalid",
      document: buildBackupDocument(
        { ...validManifest(payload), input_origin: "archive" },
        payload,
      ),
      error: /input_origin must be one of/,
    },
    {
      name: "file input roots must be empty",
      document: buildBackupDocument({ ...validManifest(payload), input_roots: ["root"] }, payload),
      error: /input_roots must be empty when input_origin is file/,
    },
    {
      name: "directory requires roots",
      document: buildBackupDocument(
        { ...validManifest(payload), input_origin: "directory", input_roots: [] },
        payload,
      ),
      error: /input_roots must be non-empty/,
    },
    ...[
      ["dir/name", /manifest input_root must be a leaf label without path separators/],
      ["a\\b", /manifest input_root must use POSIX separators/],
      [".", /manifest input_root must not contain '\.' or '\.\.' path segments/],
      ["..", /manifest input_root must not contain '\.' or '\.\.' path segments/],
      ["C:notes", /manifest input_root must be relative/],
      ["/abs", /manifest input_root must be relative/],
      ["bad\u0001", /manifest input_root must not contain control characters/],
    ].map(([root, error]) => ({
      name: `directory rejects invalid root label ${JSON.stringify(root)}`,
      document: buildBackupDocument(
        { ...validManifest(payload), input_origin: "directory", input_roots: [root] },
        payload,
      ),
      error,
    })),
    {
      name: "path encoding invalid",
      document: buildBackupDocument(
        { ...validManifest(payload), path_encoding: "legacy" },
        payload,
      ),
      error: /path_encoding must be one of/,
    },
    {
      name: "files required",
      document: buildBackupDocument({ ...validManifest(payload), files: [] }, payload),
      error: /manifest files are required/,
    },
    {
      name: "duplicate paths",
      document: buildBackupDocument(
        {
          ...validManifest(payload),
          files: [
            ["a.txt", 1, sha256(Uint8Array.of(1)), null],
            ["a.txt", 2, sha256(Uint8Array.of(2, 3)), null],
          ],
        },
        Uint8Array.of(1, 2, 3),
      ),
      error: /duplicate manifest file path/,
    },
    {
      name: "prefix table requires prefixes",
      document: buildBackupDocument(
        { ...validManifest(payload), path_encoding: "prefix_table" },
        payload,
      ),
      error: /path_prefixes is required/,
    },
    {
      name: "prefix table index out of range",
      document: buildBackupDocument(
        {
          ...validManifest(payload),
          path_encoding: "prefix_table",
          path_prefixes: ["", "root"],
          files: [[4, "a.txt", payload.length, sha256(payload), null]],
        },
        payload,
      ),
      error: /prefix_index out of range/,
    },
    {
      name: "entry hash must be bytes",
      document: buildBackupDocument(
        {
          ...validManifest(payload),
          files: [["a.txt", payload.length, Uint8Array.of(1), null]],
        },
        payload,
      ),
      error: /file hash must be 32 bytes/,
    },
    {
      name: "entry mtime type",
      document: buildBackupDocument(
        {
          ...validManifest(payload),
          files: [["a.txt", payload.length, sha256(payload), "123"]],
        },
        payload,
      ),
      error: /file mtime must be an int/,
    },
    {
      name: "gzip payload_raw_len over decompressed bound",
      document: buildBackupDocument(
        {
          ...validManifest(Uint8Array.of(1)),
          payload_codec: "gzip",
          payload_raw_len: MAX_DECOMPRESSED_PAYLOAD_BYTES + 1,
          files: [["a.txt", MAX_DECOMPRESSED_PAYLOAD_BYTES + 1, sha256(Uint8Array.of(1)), null]],
        },
        gzipPayload(Uint8Array.of(1)),
      ),
      error: /MAX_DECOMPRESSED_PAYLOAD_BYTES/,
    },
    {
      name: "gzip payload_raw_len does not match the file sizes",
      document: buildBackupDocument(
        {
          ...validManifest(Uint8Array.of(1, 2, 3, 4, 5, 6, 7, 8)),
          payload_codec: "gzip",
          payload_raw_len: 9,
        },
        gzipPayload(Uint8Array.of(1, 2, 3, 4, 5, 6, 7, 8)),
      ),
      error: /payload_raw_len must match sum of manifest file sizes/,
    },
    {
      name: "gzip data larger than payload_raw_len",
      document: buildBackupDocument(
        {
          ...validManifest(Uint8Array.of(0x41)),
          payload_codec: "gzip",
          payload_raw_len: 1,
        },
        gzipPayload(new Uint8Array(2048).fill(0x41)),
      ),
      error: /decoded payload exceeds manifest payload_raw_len/,
    },
    {
      name: "second gzip member",
      document: buildBackupDocument(
        {
          ...validManifest(payload),
          payload_codec: "gzip",
          payload_raw_len: payload.length,
        },
        concatBytes([gzipSync(payload), gzipSync(new Uint8Array())]),
      ),
      error: /invalid gzip payload/,
    },
    {
      name: "unknown payload codec",
      document: buildBackupDocument(
        { ...validManifest(payload), payload_codec: "brotli" },
        payload,
      ),
      error: /payload_codec must be one of: raw, gzip/,
    },
    {
      name: "map-style file entry",
      document: buildBackupDocument(
        {
          ...validManifest(Uint8Array.of(7)),
          files: [{ path: "a.txt", size: 1, hash: sha256(Uint8Array.of(7)), mtime: null }],
        },
        Uint8Array.of(7),
      ),
      error: /array encoding/,
    },
    {
      name: "nondeterministic manifest CBOR",
      document: buildDocumentBytes(Uint8Array.of(0x18, 0x01), new Uint8Array()),
      error: /deterministic CBOR encoding/,
    },
  ];

  for (const testCase of cases) {
    await assert.rejects(() => extractFiles(testCase.document), testCase.error, testCase.name);
  }
});

test("document decoder rejects framing-length and hash mismatches", async () => {
  const payload = Uint8Array.of(1, 2, 3);
  const manifest = validManifest(payload);
  const manifestBytes = encodeCbor(manifest);

  const badMagic = buildBackupDocument(manifest, payload);
  badMagic[0] = 0;
  await assert.rejects(() => extractFiles(badMagic), /invalid document magic/);

  const truncatedManifest = concatBytes([
    Uint8Array.from(DOCUMENT_MAGIC),
    encodeUvarint(LEGACY_BACKUP_DOCUMENT_VERSION),
    encodeUvarint(manifestBytes.length + 10),
    manifestBytes,
    encodeUvarint(payload.length),
    payload,
  ]);
  await assert.rejects(() => extractFiles(truncatedManifest), /truncated manifest/);

  const payloadMismatch = concatBytes([
    Uint8Array.from(DOCUMENT_MAGIC),
    encodeUvarint(LEGACY_BACKUP_DOCUMENT_VERSION),
    encodeUvarint(manifestBytes.length),
    manifestBytes,
    encodeUvarint(payload.length + 1),
    payload,
  ]);
  await assert.rejects(() => extractFiles(payloadMismatch), /payload length mismatch/);

  const digestMismatchManifest = {
    ...manifest,
    files: [["a.txt", payload.length, sha256(Uint8Array.of(9, 9, 9)), null]],
  };
  await assert.rejects(
    () => extractFiles(buildBackupDocument(digestMismatchManifest, payload)),
    /sha256 mismatch/,
  );

  const extraPayload = Uint8Array.of(1, 2, 3, 4);
  await assert.rejects(
    () => extractFiles(buildBackupDocument(validManifest(payload), extraPayload)),
    /payload length does not match manifest sizes/,
  );
});

test("root manifests reject file and directory conflicts for both path encodings", async () => {
  for (const paths of [
    ["a", "a/b"],
    ["a/b", "a"],
    ["caf\u00e9", "cafe\u0301/b"],
  ]) {
    const payload = Uint8Array.of(1, 2);
    for (const pathEncoding of ["direct", "prefix_table"]) {
      const manifest = {
        ...validManifest(payload),
        path_encoding: pathEncoding,
        path_prefixes: [""],
        files: paths.map((path, index) => {
          const fields = [path, 1, sha256(payload.slice(index, index + 1)), null];
          return pathEncoding === "direct" ? fields : [0, ...fields];
        }),
      };
      await assert.rejects(
        () => extractFiles(buildBackupDocument(manifest, payload)),
        /file\/directory conflict/u,
      );
    }
  }
});

test("extractFiles normalizes gzip-coded payloads", async () => {
  const rawPayload = Uint8Array.of(1, 2, 3, 4, 5, 6, 7, 8);
  const compressedPayload = gzipPayload(rawPayload);
  const manifest = {
    ...validManifest(rawPayload),
    payload_codec: "gzip",
    payload_raw_len: rawPayload.length,
  };
  const extracted = await extractFiles(buildBackupDocument(manifest, compressedPayload));
  assert.equal(extracted.files.length, 1);
  assert.equal(extracted.files[0].path, "a.txt");
  assert.deepEqual(extracted.files[0].data, rawPayload);
});

test("current and released documents recover the same paths, bytes and manifest", async () => {
  const first = Uint8Array.of(1, 2, 3);
  const second = Uint8Array.of(4, 5);
  const third = new TextEncoder().encode("backup contents".repeat(20));
  const payload = concatBytes([first, second, third]);
  const expected = [
    ["docs/a.txt", first],
    ["docs/b.txt", second],
    ["docs/sub/b.txt", third],
  ];
  for (const sealed of [true, false]) {
    for (const codec of ["raw", "gzip"]) {
      for (const pathEncoding of ["direct", "prefix_table"]) {
        const legacy = validManifest(payload);
        legacy.sealed = sealed;
        legacy.seed = sealed ? null : new Uint8Array(32).fill(7);
        legacy.payload_codec = codec;
        legacy.path_encoding = pathEncoding;
        legacy.files = expected.map(([path, data]) => [path, data.length, sha256(data), null]);
        if (codec === "gzip") legacy.payload_raw_len = payload.length;
        if (pathEncoding === "prefix_table") {
          legacy.input_origin = "directory";
          legacy.input_roots = ["docs"];
          legacy.path_prefixes = ["", "docs", "docs/sub"];
          legacy.files = [
            [0, "docs/a.txt", first.length, sha256(first), null],
            [1, "b.txt", second.length, sha256(second), null],
            [2, "b.txt", third.length, sha256(third), null],
          ];
        }
        const current = { ...legacy };
        delete current.version;
        delete current.sealed;
        delete current.payload_raw_len;
        const stored = codec === "gzip" ? gzipPayload(payload) : payload;
        const released = await extractFiles(buildBackupDocument(legacy, stored));
        const latest = await extractFiles(buildBackupDocument(current, stored, DOCUMENT_VERSION));
        assert.deepEqual(
          released.files.map(({ path, data }) => [path, data]),
          expected,
        );
        assert.equal(released.manifest.inputOrigin, legacy.input_origin);
        assert.deepEqual(released.manifest.inputRoots, legacy.input_roots);
        assert.deepEqual(latest, released);
      }
    }
  }
});

test("current documents reject removed fields and bound gzip by file sizes", async () => {
  const payload = Uint8Array.of(1, 2, 3);
  const manifest = validManifest(payload);
  delete manifest.version;
  delete manifest.sealed;
  for (const key of ["version", "sealed", "payload_raw_len"]) {
    await assert.rejects(
      () =>
        extractFiles(buildBackupDocument({ ...manifest, [key]: null }, payload, DOCUMENT_VERSION)),
      /not allowed/,
    );
  }
  manifest.payload_codec = "gzip";
  manifest.files[0][1] = 2;
  await assert.rejects(
    () => extractFiles(buildBackupDocument(manifest, gzipPayload(payload), DOCUMENT_VERSION)),
    /exceeds/,
  );
});
