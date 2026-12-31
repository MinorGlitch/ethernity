import { spawnSync } from "node:child_process";

// Keep forwarded Node flags before the discovery pattern, even when called outside kit/.
const result = spawnSync(
  process.execPath,
  ["--test", ...process.argv.slice(2), "tests/**/*.test.mjs"],
  {
    cwd: new URL("../", import.meta.url),
    stdio: "inherit",
  },
);
process.exitCode = result.status ?? 1;
