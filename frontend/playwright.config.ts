import { defineConfig, devices } from "@playwright/test";

const API_PORT = Number(process.env.E2E_API_PORT || 8100);
const WEB_PORT = Number(process.env.E2E_WEB_PORT || 3100);
const WEB_URL = `http://127.0.0.1:${WEB_PORT}`;

/**
 * Full-stack run: a real FastAPI backend (migrated with Alembic) behind a production Next.js build.
 * Every test resets the same database, so there is one worker and no parallel mode.
 */
export default defineConfig({
  testDir: "./e2e",
  outputDir: "./test-results",
  workers: 1,
  fullyParallel: false,
  // No retries: a test that only passes on the second try is a bug to look at.
  retries: 0,
  forbidOnly: Boolean(process.env.CI),
  timeout: 60_000,
  expect: { timeout: 15_000 },
  reporter: [["list"], ["html", { open: "never" }]],
  use: {
    baseURL: WEB_URL,
    locale: "en-IN",
    timezoneId: "Asia/Kolkata",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    {
      name: "api",
      command: "node e2e/support/start-api.mjs",
      url: `http://127.0.0.1:${API_PORT}/health`,
      env: { E2E_API_PORT: String(API_PORT), E2E_WEB_PORT: String(WEB_PORT) },
      reuseExistingServer: false,
      timeout: 120_000,
    },
    {
      name: "web",
      // next.config.js rewrites are fixed at build time, so the build needs BACKEND_URL too.
      command: `npm run build && npx --no-install next start -H 127.0.0.1 -p ${WEB_PORT}`,
      url: WEB_URL,
      env: {
        BACKEND_URL: `http://127.0.0.1:${API_PORT}`,
        // Keeps the browser on the same-origin proxy even if a local .env file points elsewhere.
        NEXT_PUBLIC_API_URL: "",
        NEXT_TELEMETRY_DISABLED: "1",
      },
      reuseExistingServer: false,
      timeout: 300_000,
      stdout: "pipe",
    },
  ],
});
