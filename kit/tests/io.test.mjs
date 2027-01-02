import assert from "node:assert/strict";
import { resolveObjectURL } from "node:buffer";
import test from "node:test";

import { resolveExtractDownload } from "../app/actions_export.js";
import { downloadBlob } from "../app/io.js";

test("the downloaded bytes stay available through the click and are released later", (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const payload = new Blob(["payload"]);
  let download;
  const links = new Set();
  globalThis.document = {
    body: { appendChild: (link) => links.add(link) },
    createElement: () => ({
      click() {
        download = this;
        assert.ok(links.has(this));
        assert.equal(this.download, "example.bin");
        assert.equal(resolveObjectURL(this.href).size, payload.size);
      },
      remove() {
        links.delete(this);
      },
    }),
  };
  try {
    downloadBlob(payload, "example.bin");
    assert.ok(resolveObjectURL(download.href));
    t.mock.timers.runAll();
    assert.equal(resolveObjectURL(download.href), undefined);
    assert.equal(links.size, 0);
  } finally {
    delete globalThis.document;
  }
});

test("resolveExtractDownload zips nested manifest paths to preserve directory semantics", () => {
  const nestedFile = { path: "docs/a.txt", data: new Uint8Array([1, 2, 3]) };

  const download = resolveExtractDownload(nestedFile);

  assert.equal(download.kind, "zip");
  assert.equal(download.filename, "a.txt.zip");
  assert.ok(download.blob instanceof Blob);
});

test("resolveExtractDownload keeps root files as raw downloads", () => {
  const rootFile = { path: "a.txt", data: new Uint8Array([1, 2, 3]) };

  const download = resolveExtractDownload(rootFile);

  assert.deepEqual(download, {
    kind: "raw",
    filename: "a.txt",
    bytes: rootFile.data,
  });
});
