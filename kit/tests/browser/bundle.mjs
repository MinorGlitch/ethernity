import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { readFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";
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

function checkInputIdentity() {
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
  // A programmatic click keeps the focus on the input while the error is displayed.
  document.getElementById("add").click();
  if (document.getElementById("payload-text") !== input) throw new Error("Input was replaced");
  if (document.activeElement !== input || input.selectionStart !== 1 || input.selectionEnd !== 3)
    throw new Error("Focus or selection moved");
  if (document.querySelector("details") !== details || !details.open)
    throw new Error("Details collapsed");
  if (video && (document.querySelector("video") !== video || video.srcObject !== stream))
    throw new Error("Camera preview was replaced");
}

async function checkBundleInteractions(page, backups) {
  const button = (name) => page.getByRole("button", { name, exact: true });
  const input = page.locator("#payload-text");
  const consent = page.locator("#freshness");
  const expectedFingerprint = page.locator("#fingerprint");
  const status = page.locator("#decrypt-status");
  const files = page.locator("#files ul");
  const outcome = page.locator("#files li, #decrypt-status .error").first();
  const reset = button("Start over");

  await button("Use while online").click();
  await input.waitFor();
  await page.evaluate(checkInputIdentity);
  await page.locator("#page-status .error").waitFor();
  assert.match(await page.locator("#page-status").innerText(), /could not be read/);
  assert.equal(await page.locator(".error").count(), 1);
  await reset.click();
  assert.equal(await input.inputValue(), "");
  assert.equal(await page.locator(".error").count(), 0);

  // The build drops the wording of internal errors, so check that failures still explain themselves.
  const [first] = backups;
  await input.fill(first.payload);
  await button("Add").click();
  assert.equal(await consent.isChecked(), false);
  assert.equal(await consent.and(page.getByLabel("may not include the newest update")).count(), 1);
  assert.equal(await expectedFingerprint.and(page.getByLabel("separately")).count(), 1);
  await consent.check();
  for (const [passphrase, fingerprint, expected] of [
    ["wrong", "", "The passphrase did not unlock this backup."],
    [first.passphrase, "0".repeat(64), "does not match your expected fingerprint."],
  ]) {
    await page.locator("#passphrase").fill(passphrase);
    await expectedFingerprint.fill(fingerprint);
    await button("Unlock").click();
    await outcome.waitFor({ timeout: 120000 });
    assert.equal(await status.locator(".error").count(), 1);
    const message = await status.innerText();
    assert.ok(message.includes(expected), message);
  }
  await reset.click();
  for (const backup of backups) {
    await input.fill([backup.shards, backup.payload].filter(Boolean).join("\n"));
    await button("Add").click();
    if (backup.shards) {
      // Unlock with the collected secret. Typing it again could hide a stale state.
      await page.waitForFunction(
        (secret) => document.getElementById("passphrase").value === secret,
        backup.passphrase,
        { timeout: 5000 },
      );
      await consent.check();
    } else {
      // Consecutive edits must both reach the state read by the action.
      await page.evaluate((secret) => {
        const passphrase = document.getElementById("passphrase");
        passphrase.value = secret;
        passphrase.dispatchEvent(new Event("input", { bubbles: true }));
        document.getElementById("freshness").click();
      }, backup.passphrase);
    }
    await button("Unlock").click();
    await outcome.waitFor({ timeout: 120000 });
    const message = await status.innerText();
    assert.equal(await status.locator(".error").count(), 0, message);
    assert.ok((await files.innerText()).includes(backup.path), message);
    assert.equal(message.split("Recovered ").length, 2, message);
    if (backup.updateMode) {
      assert.match(await files.innerText(), /update\.txt/);
      assert.match(message, /Recovered update 2/);
    }
    if (backup.expectedHashes) await checkDownloadedZip(page, backup.expectedHashes);
    await reset.click();
    assert.equal((await files.textContent()).includes(backup.path), false);
  }
}

export async function smokeBundle(browser, bundlePath, backups, isPrintedKit = false) {
  const loaderHtml = await readFile(bundlePath, "utf8");
  if (!isPrintedKit && !/name="ethernity-kit-compression" content="gzip"/u.test(loaderHtml)) {
    throw new Error(`${bundlePath} is not the default gzip recovery kit`);
  }
  const page = await browser.newPage();
  try {
    await page.goto(pathToFileURL(bundlePath).href);
    const ready = page.getByRole("button", { name: "Use while online", exact: true });
    const unsupported = page.getByText("Recovery kit cannot open here");
    await ready.or(unsupported).waitFor();
    assert.ok(await ready.isVisible(), `${bundlePath} rendered the unsupported-loader fallback`);
    assert.deepEqual(
      await page.evaluate(() => globalThis.__ETHERNITY_KIT_METADATA__),
      expectedMetadata,
    );
    await checkBundleInteractions(page, backups);
    const scanner = bundlePath.includes(".scanner.");
    assert.equal(await page.locator("#scanner").count(), scanner ? 1 : 0);
    if (scanner) await checkScannerImages(page);
    await checkLayout(page);
    await checkOfflineTransitions(page);
  } finally {
    await page.close();
  }
}
