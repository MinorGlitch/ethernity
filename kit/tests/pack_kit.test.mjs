import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";
import { kitScript, packKitHtml } from "../lib/pack_kit.mjs";
import { unpackKitHtml } from "./unpack_kit_test_helpers.mjs";

const original =
  '<!doctype html><html lang="en"><head><title>Kit</title></head><body><p>It\'s a \\ kit</p>\n' +
  '<script>document.title="Test"</script></body></html>';
const packed = await packKitHtml(original);

test("a packed kit opens as a page that restores itself, and releases its worker", async () => {
  const written = await unpackKitHtml(packed);
  const [, script] = written.match(/^<!doctype html><html lang=en><script>([\s\S]*)<\/script>$/);
  const document = { documentElement: {} };
  vm.runInNewContext(script, { document });
  assert.equal(
    document.documentElement.innerHTML,
    "<head><title>Kit</title></head><body><p>It's a \\ kit</p>\n",
  );
  assert.equal(document.title, "Test");
});

test("the recovery worker runs the packed script without a page", () => {
  const script = kitScript(original.replace('document.title="Test"', "globalThis.ran=true"));
  const worker = {};
  vm.runInNewContext(script, worker);
  assert.equal(worker.ran, true);
});

test("packing is deterministic", async () => {
  assert.equal(await packKitHtml(original), packed);
});

test("packing rejects a page that does not end with its only script", async () => {
  await assert.rejects(packKitHtml("<!doctype html><p>Kit</p>"), /end with its only script/);
});

for (const unavailable of [true, false]) {
  test(`packed loader reports ${unavailable ? "unavailable" : "failed"} workers`, () => {
    const status = { textContent: "Opening kit" };
    let worker;
    let revoked = false;
    let terminated = false;
    class Worker {
      constructor() {
        if (unavailable) throw Error("Workers unavailable");
        worker = this;
      }
      terminate() {
        terminated = true;
      }
    }
    const loader = packed.match(/<script>([\s\S]*?)<\/script>/)[1];
    vm.runInNewContext(loader, {
      Blob,
      Worker,
      document: {
        getElementById(id) {
          return id === "status" ? status : { textContent: "invalid decoder", remove() {} };
        },
        open() {
          assert.fail("A failed worker must not replace the page");
        },
      },
      URL: {
        createObjectURL: () => "blob:test",
        revokeObjectURL() {
          revoked = true;
        },
      },
    });
    if (!unavailable) worker.onerror();
    assert.match(status.textContent, /Could not open the kit/);
    assert.equal(revoked, true);
    assert.equal(terminated, !unavailable);
  });
}
