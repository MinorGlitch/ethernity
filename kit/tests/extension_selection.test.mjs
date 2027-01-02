import assert from "node:assert/strict";
import test from "node:test";
import { textEncoder } from "../app/constants.js";
import { recoverLatestFromPlaintextDocuments } from "../app/extensions/recovery.js";
import { encodeCbor } from "../lib/cbor.js";
import {
  validExtensionHeaderMap,
  ROOT_DOC_ID,
  EXT1_DOC_ID,
  EXT2_DOC_ID,
  OTHER_SIGN_PUB,
  buildRootPlaintext,
  buildExtensionPlaintext,
  buildExtensionDocumentBytes,
  documentFromPlaintext,
  rootDocument,
  updateDocument,
  verifiedSignature,
} from "./extension_test_data.mjs";

const acknowledgedLatest = {
  verifySignature: verifiedSignature,
  freshnessUnknownAcknowledged: true,
};

test("browser recovery replays the latest supplied authenticated extension chain", async () => {
  const rootPlaintext = buildRootPlaintext([
    { path: "a.txt", data: new TextEncoder().encode("root"), mtime: 111 },
  ]);
  const root = documentFromPlaintext({
    docId: ROOT_DOC_ID,
    ciphertextSeed: Uint8Array.of(0x10),
    plaintext: rootPlaintext,
  });
  const ext1Plaintext = buildExtensionPlaintext({
    index: 1,
    parentDocHash: root.docHash,
    rootDocHash: root.docHash,
    files: [{ path: "a.txt", data: new TextEncoder().encode("one"), mtime: 222 }],
  });
  const ext1 = documentFromPlaintext({
    docId: EXT1_DOC_ID,
    ciphertextSeed: Uint8Array.of(0x20),
    plaintext: ext1Plaintext,
  });
  const ext2Plaintext = buildExtensionPlaintext({
    index: 2,
    parentDocHash: ext1.docHash,
    rootDocHash: root.docHash,
    files: [{ path: "b.txt", data: new TextEncoder().encode("two"), mtime: 333 }],
  });
  const ext2 = documentFromPlaintext({
    docId: EXT2_DOC_ID,
    ciphertextSeed: Uint8Array.of(0x30),
    plaintext: ext2Plaintext,
  });

  const result = await recoverLatestFromPlaintextDocuments([ext2, root, ext1], acknowledgedLatest);

  assert.equal(result.selectedExtensionIndex, 2);
  assert.equal(result.freshnessScope, "supplied_carriers_only");
  assert.equal(result.manifest.inputOrigin, "directory");
  assert.deepEqual(result.manifest.inputRoots, ["reconstructed-state"]);
  assert.deepEqual(
    result.files.map((file) => [file.path, new TextDecoder().decode(file.data)]),
    [
      ["a.txt", "one"],
      ["b.txt", "two"],
    ],
  );
  assert.deepEqual(
    result.manifest.entries.map((entry) => [entry.path, entry.mtime]),
    [
      ["a.txt", 222],
      ["b.txt", 333],
    ],
  );
});

test("browser recovery rejects silent latest without a freshness decision", async () => {
  const root = rootDocument(0x11);

  await assert.rejects(
    () => recoverLatestFromPlaintextDocuments([root], { verifySignature: verifiedSignature }),
    /Enter the expected backup fingerprint, or confirm that newer updates may be missing\./u,
  );
});

test("trusted extension fingerprint binds the root signing key after complete replay", async () => {
  const root = rootDocument(0x83);
  const extension = updateDocument(0x84, { index: 1, root, text: "updated" });
  for (const extensionTarget of [
    { kind: "latest", expectedHeadDocHashHex: extension.docHashHex },
    { kind: "doc_hash", docHashHex: extension.docHashHex },
  ]) {
    const result = await recoverLatestFromPlaintextDocuments([extension, root], {
      verifySignature: verifiedSignature,
      extensionTarget,
    });
    assert.equal(result.trustBasis, "matched_expected_head");
    assert.equal(result.signingKeyVerified, true);
    assert.equal(result.selectedExtensionDocHash, extension.docHashHex);
    await assert.rejects(
      () =>
        recoverLatestFromPlaintextDocuments([extension], {
          verifySignature: verifiedSignature,
          extensionTarget,
        }),
      /exactly one root backup/u,
    );
  }
});

test("sealed standalone fingerprint verifies backup identity without verifying its signing key", async () => {
  const root = documentFromPlaintext({
    ciphertextSeed: Uint8Array.of(0x85),
    plaintext: buildRootPlaintext([{ path: "a.txt", data: textEncoder.encode("sealed") }], {
      sealed: true,
    }),
  });
  const result = await recoverLatestFromPlaintextDocuments([root], {
    verifySignature: verifiedSignature,
    extensionTarget: { kind: "latest", expectedHeadDocHashHex: root.docHashHex },
  });
  assert.equal(result.trustBasis, "matched_expected_head");
  assert.equal(result.signingKeyVerified, false);
});

test("browser recovery rejects stale latest chain when expected head differs", async () => {
  const root = rootDocument(0x70);
  const ext1 = updateDocument(0x71, { index: 1, root, text: "one" });
  const ext2 = updateDocument(0x72, { index: 2, root, parent: ext1, text: "two" });

  await assert.rejects(
    () =>
      recoverLatestFromPlaintextDocuments([root, ext1], {
        verifySignature: verifiedSignature,
        extensionTarget: {
          kind: "latest",
          expectedHeadDocHashHex: ext2.docHashHex,
        },
      }),
    /The recovered version does not match your expected fingerprint/,
  );
});

test("browser recovery reports bad selected doc hash AUTH instead of not supplied", async () => {
  const root = rootDocument(0x12);
  const ext1 = updateDocument(0x22, { index: 1, root, text: "one", signPub: OTHER_SIGN_PUB });

  await assert.rejects(
    () =>
      recoverLatestFromPlaintextDocuments([root, ext1], {
        verifySignature: verifiedSignature,
        extensionTarget: { kind: "doc_hash", docHashHex: ext1.docHashHex },
      }),
    /selected extension doc_hash .* could not be trusted: AUTH signing key does not match root signing key/,
  );
});

test("browser recovery ignores later documents that an explicit target does not need", async () => {
  const root = rootDocument(0x61);
  const update1 = updateDocument(0x62, { index: 1, root, text: "one" });
  const secondUpdate = { index: 2, root, parent: update1, text: "two" };
  const update2 = updateDocument(0x63, secondUpdate);
  const duplicateUpdate2 = updateDocument(0x64, secondUpdate);
  const foreignUpdate2 = updateDocument(0x65, { ...secondUpdate, signPub: OTHER_SIGN_PUB });
  const byIndex = { kind: "index", index: 1, expectedHeadDocHashHex: update1.docHashHex };
  const byDocHash = { kind: "doc_hash", docHashHex: update1.docHashHex };

  for (const [name, extensionTarget, documents] of [
    ["index, duplicate update 2", byIndex, [root, update2, update1, duplicateUpdate2]],
    ["doc hash, duplicate update 2", byDocHash, [duplicateUpdate2, root, update1, update2]],
    ["index, update 2 signed by another key", byIndex, [root, update1, foreignUpdate2]],
  ]) {
    let result;
    await assert.doesNotReject(async () => {
      result = await recoverLatestFromPlaintextDocuments(documents, {
        verifySignature: verifiedSignature,
        extensionTarget,
      });
    }, name);

    assert.equal(result.replayTarget, "extension", name);
    assert.equal(result.selectedExtensionIndex, 1, name);
    assert.equal(result.selectedExtensionDocHash, update1.docHashHex, name);
    assert.deepEqual(
      result.files.map((file) => [file.path, new TextDecoder().decode(file.data)]),
      [["a.txt", "one"]],
      name,
    );
  }
});

test("browser recovery rejects duplicate authenticated extension indexes for latest target", async () => {
  const root = rootDocument(0x69);
  const ext1 = updateDocument(0x6a, { index: 1, root, text: "one" });
  const secondUpdate = { index: 2, root, parent: ext1, text: "two" };
  const ext2 = updateDocument(0x6b, secondUpdate);
  const conflictingExt2 = updateDocument(0x6c, secondUpdate);

  await assert.rejects(
    () =>
      recoverLatestFromPlaintextDocuments([root, ext2, ext1, conflictingExt2], acknowledgedLatest),
    /Two signed updates have the same number \(2\)/,
  );
});

test("browser recovery rejects a supplied root AUTH that fails its checks", async () => {
  const root = rootDocument(0x1d);
  const foreignRoot = rootDocument(0x1e, { signPub: OTHER_SIGN_PUB });
  const foreignRootUpdate = updateDocument(0x1f, { index: 1, root: foreignRoot, text: "one" });
  const mismatchedRoot = {
    ...root,
    authPayload: { ...root.authPayload, docHash: new Uint8Array(32).fill(0xaa) },
  };

  for (const { name, documents, options, message } of [
    {
      name: "other signing key, root alone",
      documents: [foreignRoot],
      options: {
        verifySignature: verifiedSignature,
        extensionTarget: { kind: "root", expectedHeadDocHashHex: foreignRoot.docHashHex },
      },
      message: /AUTH signing key does not match root signing key/,
    },
    {
      name: "other signing key, root with an update",
      documents: [foreignRoot, foreignRootUpdate],
      options: acknowledgedLatest,
      message: /AUTH signing key does not match root signing key/,
    },
    {
      name: "hash of another ciphertext",
      documents: [mismatchedRoot],
      options: {
        verifySignature: verifiedSignature,
        extensionTarget: { kind: "root", expectedHeadDocHashHex: root.docHashHex },
      },
      message: /AUTH doc_hash does not match ciphertext/,
    },
    {
      name: "invalid signature",
      documents: [root],
      options: {
        verifySignature: () => false,
        extensionTarget: { kind: "root", expectedHeadDocHashHex: root.docHashHex },
      },
      message: /AUTH signature is invalid/,
    },
  ]) {
    await assert.rejects(
      () => recoverLatestFromPlaintextDocuments(documents, options),
      message,
      name,
    );
  }
});

function updateWithMalformedBody(ciphertextByte, { index, root, parent }) {
  const header = validExtensionHeaderMap();
  header.set(2, index);
  header.set(4, parent.docHash);
  header.set(5, root.docHash);
  header.set(7, 1_700_000_100 + index);
  return documentFromPlaintext({
    ciphertextSeed: Uint8Array.of(ciphertextByte),
    plaintext: buildExtensionDocumentBytes({
      headerBytes: encodeCbor(header),
      bodyBytes: Uint8Array.of(0xff),
    }),
  });
}

test("browser recovery fails closed when a supplied document cannot decode", async () => {
  const root = rootDocument(0x19);
  const malformedDocument = updateWithMalformedBody(0x29, { index: 1, root, parent: root });

  await assert.rejects(
    () => recoverLatestFromPlaintextDocuments([root, malformedDocument], acknowledgedLatest),
    /extension signed by the root key could not be decoded/,
  );
});

test("browser root-only recovery bypasses broken authenticated extension ancestry", async () => {
  const root = rootDocument(0x1b);
  const extension = updateDocument(0x2b, { index: 2, root, text: "two" });

  const result = await recoverLatestFromPlaintextDocuments([root, extension], {
    verifySignature: verifiedSignature,
    extensionTarget: { kind: "root", expectedHeadDocHashHex: root.docHashHex },
  });

  assert.equal(result.replayTarget, "root");
  assert.equal(result.selectedExtensionIndex, null);
  assert.deepEqual(
    result.files.map((file) => [file.path, new TextDecoder().decode(file.data)]),
    [["a.txt", "root"]],
  );
});

test("browser recovery does not decode later extension bodies for explicit index targets", async () => {
  const root = rootDocument(0x39);
  const ext1 = updateDocument(0x3a, { index: 1, root, text: "one" });
  const ext2 = updateWithMalformedBody(0x3b, { index: 2, root, parent: ext1 });

  const result = await recoverLatestFromPlaintextDocuments([root, ext1, ext2], {
    verifySignature: verifiedSignature,
    extensionTarget: { kind: "index", index: 1, expectedHeadDocHashHex: ext1.docHashHex },
  });
  assert.deepEqual(
    result.files.map((file) => [file.path, new TextDecoder().decode(file.data)]),
    [["a.txt", "one"]],
  );

  await assert.rejects(
    () => recoverLatestFromPlaintextDocuments([root, ext1, ext2], acknowledgedLatest),
    /extension signed by the root key could not be decoded/,
  );
});
