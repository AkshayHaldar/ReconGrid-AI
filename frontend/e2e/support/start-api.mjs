// Starts the backend for the Playwright run: empty data folder, `alembic upgrade head`, then uvicorn.
import { spawn, spawnSync } from "node:child_process";
import { existsSync, mkdirSync, rmSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const backend = path.resolve(here, "../../../backend");
// The servers run from this folder, so a developer's backend/.env is never read.
const dataDir = path.resolve(here, "../.data");
rmSync(dataDir, { recursive: true, force: true });
mkdirSync(dataDir, { recursive: true });

const sqliteFile = path.join(dataDir, "e2e.db").replace(/\\/g, "/");
const venvPython = [".venv/bin/python", ".venv/Scripts/python.exe"]
  .map((relative) => path.join(backend, relative))
  .find((candidate) => existsSync(candidate));
const python = process.env.E2E_PYTHON || venvPython || "python";

// Only these are inherited. DATABASE_URL, gateway keys and LLM keys from the shell are left behind on purpose:
// the tests delete data, and they must not call any outside service.
const inherited = ["PATH", "HOME", "USERPROFILE", "SystemRoot", "TEMP", "TMP", "TMPDIR", "LANG", "LD_LIBRARY_PATH"];
const env = Object.fromEntries(inherited.filter((name) => process.env[name]).map((name) => [name, process.env[name]]));
Object.assign(env, {
  DATABASE_URL: process.env.E2E_DATABASE_URL || `sqlite+aiosqlite:///${sqliteFile}`,
  ENV: "development",
  ENABLE_DEMO: "true",
  CORS_ORIGINS: JSON.stringify([`http://127.0.0.1:${process.env.E2E_WEB_PORT || "3100"}`]),
  RAZORPAY_KEY_ID: "",
  RAZORPAY_KEY_SECRET: "",
  RAZORPAY_WEBHOOK_SECRET: "e2e-webhook-secret", // test-only value, also used by support/seed.ts
  LLM_API_KEY: "",
  PYTHONUNBUFFERED: "1",
});

const options = { cwd: dataDir, env, stdio: "inherit" };

const migrate = spawnSync(python, ["-m", "alembic", "-c", path.join(backend, "alembic.ini"), "upgrade", "head"], options);
if (migrate.status !== 0) {
  console.error(`alembic upgrade head failed (python: ${python})`, migrate.error ?? "");
  process.exit(1);
}

const port = process.env.E2E_API_PORT || "8100";
const api = spawn(
  python,
  ["-m", "uvicorn", "app.main:app", "--app-dir", backend, "--host", "127.0.0.1", "--port", port],
  options,
);
for (const signal of ["SIGINT", "SIGTERM"]) process.on(signal, () => api.kill(signal));
api.on("exit", (code) => process.exit(code ?? 1));
