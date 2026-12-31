import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { copyFile, mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

test("the runner discovers nested kit tests from another directory and forwards filters", async (t) => {
  const root = await mkdtemp(join(tmpdir(), "ethernity-kit-tests-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const script = join(root, "scripts", "run_tests.mjs");
  await mkdir(join(root, "scripts"));
  await mkdir(join(root, "tests", "nested"), { recursive: true });
  await copyFile(new URL("../scripts/run_tests.mjs", import.meta.url), script);
  await writeFile(
    join(root, "tests", "nested", "match.test.mjs"),
    'import test from "node:test"; test("included", () => {});',
  );
  await writeFile(
    join(root, "tests", "other.test.mjs"),
    'import test from "node:test"; test("excluded", () => { throw Error("filter ignored"); });',
  );
  await writeFile(join(root, "outside.test.mjs"), 'throw Error("outside tests/");');

  const env = { ...process.env };
  delete env.NODE_TEST_CONTEXT;
  const result = spawnSync(
    process.execPath,
    [script, "--test-name-pattern=included", "--test-reporter=tap"],
    { env, encoding: "utf8" },
  );
  assert.equal(result.status, 0, result.stderr + result.stdout);
  assert.match(result.stdout, /ok \d+ - included/);
});
