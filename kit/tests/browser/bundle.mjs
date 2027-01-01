import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { readFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";
import { waitForPageState } from "./support.mjs";
import { checkScannerImages } from "./scanner.mjs";
import { checkOfflineTransitions } from "./network.mjs";
import { expectedMetadata } from "./metadata.mjs";
import { checkLayout } from "./layout.mjs";

async function checkDownloadedZip(page, expectedHashes) {
  const [download] = await Promise.all([
    page.waitForEvent("download", { timeout: 10000 }),
    page.getByRole("button", { name: "Download all as ZIP", exact: true }).click(),
  ]);
  assert.equal(download.suggestedFilename(), "recovered_files.zip");
  // Use an independent ZIP reader. Keep duplicate entries visible in the comparison.
  const entries = execFileSync(process.platform === "win32" ? "python" : "python3", [
    "-c",
    `import hashlib, json, sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as archive:
    print(json.dumps([[item.filename, hashlib.sha256(archive.read(item)).hexdigest()]
                      for item in archive.infolist()]))`,
    await download.path(),
  ]);
  assert.deepEqual(JSON.parse(entries).sort(), Object.entries(expectedHashes).sort());
}

async function checkBundleInteractions(backups) {
  const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
  const check = (condition, message) => {
    if (!condition) throw new Error(message);
  };
  const click = async (label) => {
    const button = Array.from(document.querySelectorAll("button")).find(
      (item) => item.textContent.trim() === label,
    );
    check(button, `Missing button: ${label}`);
    check(!button.disabled, `Disabled button: ${label}`);
    button.click();
    await tick();
  };
  await click("Use while online");
  check(document.getElementById("payload-text"), "Online entry requires another confirmation");
  const input = document.getElementById("payload-text");
  const details = document.querySelector("details");
  const video = document.querySelector("video");
  const stream = video ? new MediaStream() : null;
  if (video) video.srcObject = stream;
  details.open = true;
  input.focus();
  input.value = "invalid text";
  input.setSelectionRange(1, 3);
  input.dispatchEvent(new Event("input", { bubbles: true }));
  await tick();
  check(document.getElementById("payload-text") === input, "Input was replaced");
  check(
    document.activeElement === input && input.selectionStart === 1 && input.selectionEnd === 3,
    "Focus or selection moved",
  );
  check(document.querySelector("details") === details && details.open, "Details collapsed");
  if (video)
    check(
      document.querySelector("video") === video && video.srcObject === stream,
      "Camera preview was replaced",
    );
  await click("Add");
  check(
    document.getElementById("page-status").textContent.includes("could not be read"),
    "Updated event handler did not read current input",
  );
  check(document.querySelectorAll(".error").length === 1, "Expected one error message");
  await click("Start over");
  check(input.value === "", "Reset did not update the existing input");
  const setInput = async (element, value) => {
    element.value = value;
    element.dispatchEvent(new Event("input", { bubbles: true }));
    await tick();
  };
  // The build drops the wording of internal errors, so check that failures still explain themselves.
  const [first] = backups;
  await setInput(input, first.payload);
  await click("Add");
  const consent = document.getElementById("freshness");
  check(
    !consent.checked && consent.labels[0].textContent.includes("may not include the newest update"),
    "Missing explicit warning about stale pages",
  );
  check(
    document.getElementById("fingerprint").labels[0].textContent.includes("separately"),
    "Missing instruction to check the fingerprint against a separate record",
  );
  consent.click();
  for (const [passphrase, fingerprint, expected] of [
    ["wrong", "", "The passphrase did not unlock this backup."],
    [first.passphrase, "0".repeat(64), "does not match your expected fingerprint."],
  ]) {
    await setInput(document.getElementById("passphrase"), passphrase);
    await setInput(document.getElementById("fingerprint"), fingerprint);
    await click("Unlock");
    const status = document.getElementById("decrypt-status");
    for (let attempt = 0; attempt < 2400 && !status.querySelector(".error"); attempt += 1) {
      await new Promise((resolve) => setTimeout(resolve, 50));
    }
    check(status.textContent.includes(expected), `Wrong failure text: ${status.textContent}`);
  }
  await click("Start over");
  for (const backup of backups) {
    // Backup pages and recovery sheets go into one box, in any order.
    await setInput(input, [backup.shards, backup.payload].filter(Boolean).join("\n"));
    await click("Add");
    const passphrase = document.getElementById("passphrase");
    if (backup.shards) {
      for (let attempt = 0; attempt < 200 && passphrase.value !== backup.passphrase; attempt++) {
        await new Promise((resolve) => setTimeout(resolve, 25));
      }
      check(passphrase.value === backup.passphrase, "Recovery sheets did not fill the passphrase");
    }
    // Consecutive edits must both reach the state read by the action.
    passphrase.value = backup.passphrase;
    passphrase.dispatchEvent(new Event("input", { bubbles: true }));
    document.getElementById("freshness").click();
    await tick();
    await click("Unlock");
    for (let attempt = 0; attempt < 2400; attempt += 1) {
      if (document.querySelector("#files ul").textContent.includes(backup.path)) break;
      await new Promise((resolve) => setTimeout(resolve, 50));
    }
    check(
      document.querySelector("#files ul").textContent.includes(backup.path),
      `Recovery did not extract the file: ${document.getElementById("app").textContent}`,
    );
    check(
      document.getElementById("decrypt-status").textContent.split("Recovered ").length === 2,
      "Recovery result is missing or duplicated",
    );
    if (backup.updateMode) {
      check(
        document.querySelector("#files ul").textContent.includes("update.txt"),
        "Missing updated file",
      );
      check(
        document.getElementById("app").textContent.includes("Recovered update 2"),
        "Wrong update selected",
      );
    }
    if (backup.expectedHashes) await window.checkDownloadedZip(backup.expectedHashes);
    await click("Start over");
    check(
      !document.querySelector("#files ul").textContent.includes(backup.path),
      "Reset retained recovered files",
    );
  }
  return "ui-ok";
}

export async function smokeBundle(browser, bundlePath, backups, isPrintedKit = false) {
  const loaderHtml = await readFile(bundlePath, "utf8");
  if (!isPrintedKit && !/name="ethernity-kit-compression" content="gzip"/u.test(loaderHtml)) {
    throw new Error(`${bundlePath} is not the default gzip recovery kit`);
  }
  await waitForPageState(browser, pathToFileURL(bundlePath).href, {
    attempts: 300,
    isReady: ({ html }) => html.includes(">Use while online</button>"),
    failureForState: ({ text }) =>
      text.includes("Recovery kit cannot open here")
        ? `${bundlePath} rendered the unsupported-loader fallback`
        : null,
    timeoutMessage: `${bundlePath} did not boot the recovery app`,
    async onReady(page) {
      assert.deepEqual(
        await page.evaluate(() => globalThis.__ETHERNITY_KIT_METADATA__),
        expectedMetadata,
      );
      await page.exposeFunction("checkDownloadedZip", (hashes) => checkDownloadedZip(page, hashes));
      const result = await page.evaluate(checkBundleInteractions, backups);
      if (result !== "ui-ok") throw new Error(`Kit interaction check failed: ${result}`);
      const scanner = bundlePath.includes(".scanner.");
      assert.equal(await page.locator("#scanner").count(), scanner ? 1 : 0);
      if (scanner) await checkScannerImages(page);
      await checkLayout(page);
      await checkOfflineTransitions(page);
    },
  });
}
