export async function checkLayout(page) {
  const originalViewport = page.viewportSize();
  for (const [width, columns] of [
    [320, 1],
    [375, 1],
    [800, 2],
    [1280, 2],
  ]) {
    await page.setViewportSize({ width, height: 800 });
    await page.evaluate(
      ({ width, columns }) => {
        const check = (condition, message) => {
          if (!condition) throw new Error(`${message} at ${width} px`);
        };
        const online = document.getElementById("use-online");
        if (online.offsetParent) online.click();
        const input = document.getElementById("payload-text");
        input.value = "ybnr".repeat(200);
        input.dispatchEvent(new Event("input", { bubbles: true }));
        const add = document.getElementById("payload-text").getBoundingClientRect();
        const unlock = document.getElementById("passphrase").getBoundingClientRect();
        check(
          document.documentElement.scrollWidth <= document.documentElement.clientWidth,
          "The page scrolls sideways",
        );
        check(
          columns === 1 ? unlock.top > add.bottom : unlock.left > add.right,
          `The steps do not fill ${columns} column(s)`,
        );
        document.getElementById("reset").click();
      },
      { width, columns },
    );
  }
  if (originalViewport) await page.setViewportSize(originalViewport);
}
