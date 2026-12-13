import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import nextConfig from "../next.config.mjs";

test("allows the local hosts used to access the Next.js development server", () => {
  assert.deepEqual(nextConfig.allowedDevOrigins, ["localhost", "127.0.0.1"]);
});

test("environment template does not contain fake provider credentials", () => {
  const example = readFileSync(new URL("../.env.example", import.meta.url), "utf8");
  assert.match(example, /^GEMINI_API_KEY=$/m);
  assert.match(example, /^GEMINI_MODEL=gemini-2\.5-flash$/m);
  assert.match(example, /^FINNHUB_API_KEY=$/m);
  assert.match(example, /^MARKET_DATA_PROVIDER=unconfigured$/m);
  assert.match(example, /^MARKET_DATA_CSV_DIR=$/m);
  assert.match(example, /^UPSTOX_ACCESS_TOKEN=$/m);
});
