import assert from "node:assert/strict";
import { dirname, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

export const kitDir = resolve(dirname(fileURLToPath(import.meta.url)), "../..");

export async function checkTestPage(browser, htmlPath, name, timeout) {
  const page = await browser.newPage();
  try {
    // Local-file loading is intentional: WebKit workers have different Blob behavior here.
    await page.goto(pathToFileURL(htmlPath).href);
    const result = page.getByText(new RegExp(`^${name}-(ok|error:)`));
    assert.equal(await result.textContent({ timeout }), `${name}-ok`);
  } finally {
    await page.close();
  }
}
