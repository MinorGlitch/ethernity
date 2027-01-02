import assert from "node:assert/strict";
import test from "node:test";
import { gzipSync } from "node:zlib";
import { sha256 } from "@noble/hashes/sha2.js";
import {
  MAX_DECOMPRESSED_PAYLOAD_BYTES,
  MAX_EXTENSION_INDEX,
  textEncoder,
} from "../app/constants.js";
import { decodeExtensionDocument } from "../app/extensions/document.js";
import { defaultExtensionChunker } from "../app/extensions/chunking.js";
import { encodeCbor } from "../lib/cbor.js";
import { bytesToHex } from "../lib/bytes.js";
import { concatBytes } from "./protocol_test_data.mjs";
import {
  CHUNKING,
  buildExtensionPlaintext,
  buildExtensionDocumentBytes,
  validExtensionHeaderMap,
  validExtensionHeaderBytes,
} from "./extension_test_data.mjs";

function validExtensionBodyMap() {
  const data = new TextEncoder().encode("x");
  const chunkId = sha256(data);
  return new Map([
    [1, [["a.txt", data.length, sha256(data), null, [[chunkId, data.length]]]]],
    [2, [[chunkId, 0, data.length, data]]],
  ]);
}

function validExtensionBodyBytes() {
  return encodeCbor(validExtensionBodyMap());
}

function extensionBodyWithGzipChunkBytes(gzipData) {
  const data = new TextEncoder().encode("x");
  const chunkId = sha256(data);
  return encodeCbor(
    new Map([
      [1, [["a.txt", data.length, sha256(data), null, [[chunkId, data.length]]]]],
      [2, [[chunkId, 1, data.length, gzipData]]],
    ]),
  );
}

function extensionHeaderWithIndexBytes(versionBytes) {
  const pairs = [
    [encodeCbor(2), versionBytes],
    [encodeCbor(4), encodeCbor(new Uint8Array(32).fill(1))],
    [encodeCbor(5), encodeCbor(new Uint8Array(32).fill(2))],
    [encodeCbor(7), encodeCbor(1_700_000_100)],
    [encodeCbor(10), encodeCbor([1, CHUNKING.targetSize, CHUNKING.minSize, CHUNKING.maxSize])],
    [encodeCbor(13), encodeCbor("incremental")],
  ];
  return concatBytes([Uint8Array.of(0xa6), ...pairs.flat()]);
}

function headerWith(key, value) {
  return encodeCbor(validExtensionHeaderMap().set(key, value));
}

function headerWithout(key) {
  const header = validExtensionHeaderMap();
  header.delete(key);
  return encodeCbor(header);
}

function bodyWith(key, value) {
  return encodeCbor(validExtensionBodyMap().set(key, value));
}

function bodyWithout(key) {
  const body = validExtensionBodyMap();
  body.delete(key);
  return encodeCbor(body);
}

function bodyWithFileSizes(fileSize, chunkSize) {
  const chunkId = new Uint8Array(32).fill(0x42);
  return encodeCbor(
    new Map([
      [1, [["large.bin", fileSize, new Uint8Array(32), null, [[chunkId, chunkSize]]]]],
      [2, []],
    ]),
  );
}

function inlineChunkLimitExtensionBodyBytes() {
  const firstChunkId = new Uint8Array(32).fill(1);
  const secondChunkId = new Uint8Array(32).fill(2);
  return encodeCbor(
    new Map([
      [
        1,
        [
          [
            "a.bin",
            MAX_DECOMPRESSED_PAYLOAD_BYTES,
            new Uint8Array(32),
            null,
            [[firstChunkId, MAX_DECOMPRESSED_PAYLOAD_BYTES]],
          ],
          ["b.bin", 1, new Uint8Array(32), null, [[secondChunkId, 1]]],
        ],
      ],
      [
        2,
        [
          [firstChunkId, 1, MAX_DECOMPRESSED_PAYLOAD_BYTES, Uint8Array.of(0x1f)],
          [secondChunkId, 1, 1, Uint8Array.of(0x1f)],
        ],
      ],
    ]),
  );
}

function chunkOffsetsAndHashes(chunks) {
  const offsets = [];
  const hashes = [];
  let offset = 0;
  for (const chunk of chunks) {
    offset += chunk.length;
    offsets.push(offset);
    hashes.push(bytesToHex(sha256(chunk)));
  }
  return { offsets, hashes };
}

function repeatedRange256(times) {
  const out = new Uint8Array(256 * times);
  for (let index = 0; index < out.length; index += 1) {
    out[index] = index % 256;
  }
  return out;
}

function hashSequence(count) {
  const out = new Uint8Array(count * 32);
  const input = new Uint8Array(4);
  const view = new DataView(input.buffer);
  for (let index = 0; index < count; index += 1) {
    view.setUint32(0, index, false);
    out.set(sha256(input), index * 32);
  }
  return out;
}

test("extension document rejects malformed headers and bodies", async () => {
  const unknownHeaderKeys = /extension header contains unknown keys/;
  const unsupportedMode = /unsupported extension update mode/;
  const overLimit = MAX_DECOMPRESSED_PAYLOAD_BYTES + 1;
  const cases = [
    {
      name: "non-map header",
      headerBytes: encodeCbor([]),
      message: /extension header must be a map/,
    },
    { name: "header key 99", headerBytes: headerWith(99, true), message: unknownHeaderKeys },
    { name: "nested schema", headerBytes: headerWith(1, 2), message: unknownHeaderKeys },
    { name: "removed key 1", headerBytes: headerWith(1, null), message: unknownHeaderKeys },
    { name: "removed key 11", headerBytes: headerWith(11, null), message: unknownHeaderKeys },
    { name: "removed key 12", headerBytes: headerWith(12, null), message: unknownHeaderKeys },
    {
      name: "no update mode",
      headerBytes: headerWithout(13),
      message: /extension header key 13 is required/,
    },
    { name: "null update mode", headerBytes: headerWith(13, null), message: unsupportedMode },
    { name: "empty update mode", headerBytes: headerWith(13, ""), message: unsupportedMode },
    {
      name: "unknown update mode",
      headerBytes: headerWith(13, "differential"),
      message: unsupportedMode,
    },
    { name: "boolean update mode", headerBytes: headerWith(13, true), message: unsupportedMode },
    { name: "number update mode", headerBytes: headerWith(13, 1), message: unsupportedMode },
    {
      name: "float index",
      headerBytes: extensionHeaderWithIndexBytes(Uint8Array.of(0xf9, 0x3c, 0x00)),
      message: /extension header index must be an int/,
    },
    {
      name: "nondeterministic index",
      headerBytes: extensionHeaderWithIndexBytes(Uint8Array.of(0x18, 0x01)),
      message: /deterministic CBOR encoding/,
    },
    {
      name: "index over the limit",
      headerBytes: headerWith(2, MAX_EXTENSION_INDEX + 1),
      message: /extension header index exceeds MAX_EXTENSION_INDEX/,
    },
    {
      name: "chunking min_size under the limit",
      headerBytes: headerWith(10, [1, 16 * 1024, 2 * 1024, 64 * 1024]),
      message: /extension chunking min_size must be >= 4096/,
    },
    {
      name: "chunking max_size over the limit",
      headerBytes: headerWith(10, [1, 16 * 1024, 4 * 1024, overLimit]),
      message: /extension chunking max_size must be <= MAX_DECOMPRESSED_PAYLOAD_BYTES/,
    },
    {
      name: "chunking sizes out of order",
      headerBytes: headerWith(10, [1, 32 * 1024, 64 * 1024, 128 * 1024]),
      message: /extension chunking sizes must satisfy min_size <= target_size <= max_size/,
    },
    {
      name: "body key 99",
      bodyBytes: bodyWith(99, []),
      message: /extension body contains unknown keys/,
    },
    {
      name: "no body chunks",
      bodyBytes: bodyWithout(2),
      message: /extension body files and chunks are required/,
    },
    {
      name: "file size over the limit",
      bodyBytes: bodyWithFileSizes(overLimit, overLimit),
      message: /extension file size exceeds MAX_DECOMPRESSED_PAYLOAD_BYTES/,
    },
    {
      name: "chunk_ref over the limit",
      bodyBytes: bodyWithFileSizes(MAX_DECOMPRESSED_PAYLOAD_BYTES, overLimit),
      message: /extension chunk_ref uncompressed_len exceeds MAX_DECOMPRESSED_PAYLOAD_BYTES/,
    },
    {
      name: "inline raw_len total over the limit, before gzip decode",
      bodyBytes: inlineChunkLimitExtensionBodyBytes(),
      message: /extension inline chunk bytes exceed MAX_DECOMPRESSED_PAYLOAD_BYTES/,
    },
  ];

  for (const {
    name,
    headerBytes = validExtensionHeaderBytes(),
    bodyBytes = validExtensionBodyBytes(),
    message,
  } of cases) {
    const document = buildExtensionDocumentBytes({ headerBytes, bodyBytes });
    await assert.rejects(decodeExtensionDocument(document), message, name);
  }
});

test("extension chunker matches Algorithm 1 conformance vectors", () => {
  const vectors = [
    {
      data: new Uint8Array(),
      offsets: [],
      hashes: [],
    },
    {
      data: repeatedRange256(512),
      offsets: [65536, 131072],
      hashes: [
        "7daca2095d0438260fa849183dfc67faa459fdf4936e1bc91eec6b281b27e4c2",
        "7daca2095d0438260fa849183dfc67faa459fdf4936e1bc91eec6b281b27e4c2",
      ],
    },
    {
      data: hashSequence(4096),
      offsets: [18096, 26931, 43917, 62046, 73496, 93396, 110690, 125496, 130017, 131072],
      hashes: [
        "2ee1e2166281185f001965a7c45631c880b8732f3f48a3f23d61805da105dda8",
        "eb1e03f0bac68f0171871be76601ab5e8ff1cd0b6ebe65fec952d4008d49d8ba",
        "715518ae12c7f500032a27dd79d7605f65e3b407ee2fe4b069f6deb8234ad476",
        "878633ff4a700041ebd6d4d852aed0215f6710cf6991d4f321a3b2fd2b2be830",
        "782c360b17d0e7cf76562843a8a199572c79e424f914ec72a79b35c2a5953480",
        "da2fa8816f90d81e80df05a7728bc46329dc0d77ea994cf91a21d4a4ae7d5fb1",
        "67b130801247f8d07cd21510e6bc3f37bb5b6a382b68ce9d622e464585647b38",
        "e8b033381f576d7d299a60c4fde4a718d3ebe2d15f6a914d2e5d5188108cc701",
        "eb32376d8f8546f442fac429456036034c22a9cee10c70fd39c3f575abe5696e",
        "dfd9fa02180e25f17871e98fd975ba8145952dc3e48f01b28ba4f1f8bee17df5",
      ],
    },
    {
      data: new TextEncoder().encode("alpha beta gamma delta\n".repeat(4096)),
      offsets: [65536, 94208],
      hashes: [
        "bfa07175ee95b43642ae3fbcad382d7ecf5dd7fad2d496933ad68e7f14f803af",
        "d4ffdf00862a1b920325b2fabc25e8621cbb7ce8171803702285b078fd0259c2",
      ],
    },
  ];

  for (const vector of vectors) {
    const chunks = defaultExtensionChunker(vector.data, CHUNKING);
    assert.deepEqual(chunkOffsetsAndHashes(chunks), {
      offsets: vector.offsets,
      hashes: vector.hashes,
    });
  }
});

test("extension document accepts a custom FastCDC profile", async () => {
  const header = validExtensionHeaderMap();
  header.set(10, [1, 32 * 1024, 8 * 1024, 128 * 1024]);

  const decoded = await decodeExtensionDocument(
    buildExtensionDocumentBytes({
      headerBytes: encodeCbor(header),
      bodyBytes: validExtensionBodyBytes(),
    }),
  );

  assert.deepEqual(decoded.header.chunking, {
    algorithmId: 1,
    targetSize: 32 * 1024,
    minSize: 8 * 1024,
    maxSize: 128 * 1024,
  });
});

test("extension document accepts file order by Unicode code point", async () => {
  const codePointSortedBeforeSupplementary = "\ue000.txt";
  const supplementaryPath = "\u{10000}.txt";
  const document = buildExtensionPlaintext({
    index: 1,
    parentDocHash: new Uint8Array(32).fill(1),
    rootDocHash: new Uint8Array(32).fill(2),
    files: [
      {
        path: codePointSortedBeforeSupplementary,
        data: textEncoder.encode("first"),
      },
      {
        path: supplementaryPath,
        data: textEncoder.encode("second"),
      },
    ],
  });

  const decoded = await decodeExtensionDocument(document);

  assert.deepEqual(
    decoded.files.map((file) => file.path),
    [codePointSortedBeforeSupplementary, supplementaryPath],
  );
});

test("extension document accepts single-member gzip chunks", async () => {
  const data = new TextEncoder().encode("x");
  const document = buildExtensionDocumentBytes({
    bodyBytes: extensionBodyWithGzipChunkBytes(gzipSync(data)),
  });

  const decoded = await decodeExtensionDocument(document);
  assert.equal(decoded.files[0].path, "a.txt");
});

test("extension document rejects trailing gzip members", async () => {
  const data = new TextEncoder().encode("x");
  const document = buildExtensionDocumentBytes({
    bodyBytes: extensionBodyWithGzipChunkBytes(
      new Uint8Array([...gzipSync(data), ...gzipSync(new Uint8Array())]),
    ),
  });

  await assert.rejects(() => decodeExtensionDocument(document), /invalid gzip chunk/);
});
