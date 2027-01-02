import { RecoveryError } from "../lib/errors.js";
import assert from "node:assert/strict";
import test from "node:test";
import { MAX_CIPHERTEXT_BYTES, MAX_RECOVERY_DOCUMENTS } from "../app/constants.js";
import { recoverLatestFromEncryptedDocuments } from "../app/extensions/recovery.js";
import { bytesToHex } from "../lib/bytes.js";
import {
  OTHER_SIGN_PUB,
  SIGNATURE,
  rootDocument,
  updateDocument,
  encryptedDocument,
  documentFromPlaintext,
  verifiedSignature,
} from "./extension_test_data.mjs";

test("encrypted recovery refuses an unacknowledged latest version before decrypting", async () => {
  const root = rootDocument(0x16);
  await assert.rejects(
    () =>
      recoverLatestFromEncryptedDocuments([root], "pw", () => assert.fail("unexpected decrypt"), {
        freshnessUnknownAcknowledged: false,
        verifySignature: verifiedSignature,
      }),
    /confirm that newer updates may be missing/,
  );
});

test("browser encrypted recovery fails closed when a supplied document cannot decrypt", async () => {
  const root = rootDocument(0x16);
  const extension = encryptedDocument(Uint8Array.of(0x26));

  await assert.rejects(
    () =>
      recoverLatestFromEncryptedDocuments(
        [root, extension],
        "pw",
        async (ciphertext) => {
          if (bytesToHex(ciphertext) === bytesToHex(root.ciphertext)) {
            return root.plaintext;
          }
          throw new Error("damaged age payload");
        },
        { verifySignature: verifiedSignature, freshnessUnknownAcknowledged: true },
      ),
    /one or more supplied backup documents could not be decrypted/,
  );
});

test("browser latest recovery rejects a failed scrypt preflight before any KDF work", async () => {
  let decryptCalls = 0;
  const decrypt = async () => {
    decryptCalls += 1;
    throw new Error("decrypt must not run");
  };
  decrypt.preflightBatch = () => ({
    errors: [null, "scrypt work factor must be between 1 and 22"],
  });

  await assert.rejects(
    () =>
      recoverLatestFromEncryptedDocuments(
        [{ ciphertext: Uint8Array.of(1) }, { ciphertext: Uint8Array.of(2) }],
        "pw",
        decrypt,
        { freshnessUnknownAcknowledged: true },
      ),
    /scrypt work factor must be between 1 and 22/,
  );
  assert.equal(decryptCalls, 0);
});

test("browser latest recovery rejects an invalid supplied AUTH before any KDF work", async () => {
  const document = rootDocument(0x71);
  let decryptCalls = 0;
  let verifyCalls = 0;

  await assert.rejects(
    () =>
      recoverLatestFromEncryptedDocuments(
        [document],
        "pw",
        async () => {
          decryptCalls += 1;
          throw new Error("decrypt must not run");
        },
        {
          freshnessUnknownAcknowledged: true,
          verifySignature() {
            verifyCalls += 1;
            return false;
          },
        },
      ),
    /AUTH signature is invalid/,
  );
  assert.equal(verifyCalls, 1);
  assert.equal(decryptCalls, 0);
});

test("browser latest recovery rejects mixed advertised authorities before any KDF work", async () => {
  const documents = [rootDocument(0x72), rootDocument(0x73, { signPub: OTHER_SIGN_PUB })];
  let decryptCalls = 0;
  let verifyCalls = 0;

  await assert.rejects(
    () =>
      recoverLatestFromEncryptedDocuments(
        documents,
        "pw",
        async () => {
          decryptCalls += 1;
          throw new Error("decrypt must not run");
        },
        {
          freshnessUnknownAcknowledged: true,
          verifySignature() {
            verifyCalls += 1;
            return true;
          },
        },
      ),
    /multiple signing keys/,
  );
  assert.equal(verifyCalls, 2);
  assert.equal(decryptCalls, 0);
});

test("browser root-only recovery skips an unrelated document with invalid AUTH", async () => {
  const root = rootDocument(0x74);
  const unrelated = documentFromPlaintext({
    ciphertextSeed: Uint8Array.of(0x75),
    plaintext: Uint8Array.of(0),
  });
  unrelated.authPayload = {
    ...unrelated.authPayload,
    signature: new Uint8Array(64).fill(0x77),
  };
  let decryptCalls = 0;

  const result = await recoverLatestFromEncryptedDocuments(
    [root, unrelated],
    "pw",
    async (ciphertext) => {
      decryptCalls += 1;
      assert.equal(bytesToHex(ciphertext), bytesToHex(root.ciphertext));
      return root.plaintext;
    },
    {
      extensionTarget: { kind: "root", expectedHeadDocHashHex: root.docHashHex },
      verifySignature(_docHash, _signPub, signature) {
        return signature[0] === SIGNATURE[0];
      },
    },
  );

  assert.equal(decryptCalls, 1);
  assert.equal(result.replayTarget, "root");
});

test("browser encrypted recovery rejects caller-supplied doc hash metadata", async () => {
  const root = rootDocument(0x56);
  const tampered = {
    ...root,
    docHash: new Uint8Array(32).fill(0xaa),
    docHashHex: "aa".repeat(32),
  };

  await assert.rejects(
    () =>
      recoverLatestFromEncryptedDocuments([tampered], "pw", async () => root.plaintext, {
        verifySignature: verifiedSignature,
        extensionTarget: { kind: "root", expectedHeadDocHashHex: root.docHashHex },
      }),
    /supplied doc_hash does not match derived ciphertext identity/,
  );
});

test("browser encrypted recovery enforces its size caps before decrypting", async () => {
  const tooMany = Array.from({ length: MAX_RECOVERY_DOCUMENTS + 1 }, (_value, index) => ({
    ciphertext: Uint8Array.of(index & 0xff),
  }));
  const tooLarge = [{ ciphertext: new Uint8Array(MAX_CIPHERTEXT_BYTES + 1) }];

  for (const [name, documents, message] of [
    ["document count", tooMany, /MAX_RECOVERY_DOCUMENTS/],
    ["document bytes", tooLarge, /MAX_CIPHERTEXT_BYTES/],
  ]) {
    let decryptCalls = 0;
    const decrypt = async () => {
      decryptCalls += 1;
      return new Uint8Array();
    };
    await assert.rejects(
      () =>
        recoverLatestFromEncryptedDocuments(documents, "pw", decrypt, {
          freshnessUnknownAcknowledged: true,
        }),
      message,
      name,
    );
    assert.equal(decryptCalls, 0, name);
  }
});

test("browser encrypted recovery ignores later decrypt failures for an explicit index target", async () => {
  const root = rootDocument(0x46);
  const ext1 = updateDocument(0x47, { index: 1, root, text: "one" });
  const ext2 = encryptedDocument(Uint8Array.of(0x48));

  const result = await recoverLatestFromEncryptedDocuments(
    [root, ext2, ext1],
    "pw",
    async (ciphertext) => {
      if (bytesToHex(ciphertext) === bytesToHex(root.ciphertext)) return root.plaintext;
      if (bytesToHex(ciphertext) === bytesToHex(ext1.ciphertext)) return ext1.plaintext;
      throw new Error("damaged age payload");
    },
    {
      verifySignature: verifiedSignature,
      extensionTarget: { kind: "index", index: 1, expectedHeadDocHashHex: ext1.docHashHex },
    },
  );

  assert.equal(result.selectedExtensionIndex, 1);
  assert.deepEqual(
    result.files.map((file) => [file.path, new TextDecoder().decode(file.data)]),
    [["a.txt", "one"]],
  );
});

test("browser encrypted recovery reports selected doc hash decrypt failure", async () => {
  const root = rootDocument(0x49);
  const extension = encryptedDocument(Uint8Array.of(0x4a));

  await assert.rejects(
    () =>
      recoverLatestFromEncryptedDocuments(
        [root, extension],
        "pw",
        async (ciphertext) => {
          if (bytesToHex(ciphertext) === bytesToHex(root.ciphertext)) return root.plaintext;
          throw new Error("damaged age payload");
        },
        {
          verifySignature: verifiedSignature,
          extensionTarget: { kind: "doc_hash", docHashHex: extension.docHashHex },
        },
      ),
    /selected extension doc_hash .* could not be decrypted: damaged age payload/,
  );
});

test("browser root-only encrypted recovery ignores a supplied extension decrypt failure", async () => {
  const root = rootDocument(0x1a);
  const extension = encryptedDocument(Uint8Array.of(0x2a));

  let decryptCalls = 0;
  const decrypt = async (ciphertext) => {
    decryptCalls += 1;
    if (bytesToHex(ciphertext) === bytesToHex(root.ciphertext)) return root.plaintext;
    throw new Error("preflight-rejected document must not be decrypted");
  };
  decrypt.preflightBatch = () => ({
    errors: [
      null,
      new RecoveryError("RECOVERY_RESOURCE_LIMIT", "scrypt work factor is unsupported"),
    ],
  });

  const result = await recoverLatestFromEncryptedDocuments([root, extension], "pw", decrypt, {
    verifySignature: verifiedSignature,
    extensionTarget: { kind: "root", expectedHeadDocHashHex: root.docHashHex },
  });

  assert.equal(decryptCalls, 1);
  assert.equal(result.replayTarget, "root");
  assert.equal(result.selectedExtensionIndex, null);
  assert.deepEqual(
    result.files.map((file) => [file.path, new TextDecoder().decode(file.data)]),
    [["a.txt", "root"]],
  );
});
