import { pathToFileURL } from "node:url";

export const expectedMetadata = {
  capability: "ethernity-unanchored-rescue",
  version: 1,
  supported_document_versions: [1, 2],
};

export async function checkPrintedMetadata(browser, bundlePath) {
  for (const [metadata, errorText] of [
    [{ ...expectedMetadata, capability: "unknown" }, "unsupported recovery kit capability"],
    [
      { ...expectedMetadata, supported_document_versions: [1] },
      "recovery kit does not support document version 2",
    ],
  ]) {
    const page = await browser.newPage();
    try {
      await page.addInitScript((value) => {
        globalThis.__ETHERNITY_KIT_METADATA__ = value;
      }, metadata);
      const [error] = await Promise.all([
        page.waitForEvent("pageerror", { timeout: 10000 }),
        page.goto(pathToFileURL(bundlePath).href),
      ]);
      if (!error.message.includes(errorText)) throw error;
    } finally {
      await page.close();
    }
  }
}
