import { defineConfig, devices } from '@playwright/test';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const API_PORT = 8011, SITE_PORT = 8766, UI_PORT = 4173;
const dbDir = mkdtempSync(join(tmpdir(), 'gadl-e2e-'));
const py = process.env.PYTHON || '../backend/.venv/bin/python';

export default defineConfig({
  testDir: './e2e',
  timeout: 120_000,
  expect: { timeout: 30_000 },
  workers: 1,
  reporter: [['list']],
  use: { baseURL: `http://127.0.0.1:${UI_PORT}`, trace: 'off', viewport: { width: 1366, height: 900 } },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'], viewport: { width: 1366, height: 900 } } }],
  webServer: [
    { command: `${py} ../backend/tests/fixture_server.py ${SITE_PORT}`, url: `http://127.0.0.1:${SITE_PORT}/normal.html`, reuseExistingServer: false },
    {
      command: `${py} -m uvicorn app.main:app --port ${API_PORT} --app-dir ../backend`,
      url: `http://127.0.0.1:${API_PORT}/health`, reuseExistingServer: false, timeout: 60_000,
      // The e2e site runs on localhost, so private targets are allowed for this test server only.
      env: { GA_DB_PATH: join(dbDir, 'e2e.db'), SECRETS_DIR: join(dbDir, 'secrets'), ALLOW_PRIVATE_TARGETS: 'true', LOG_LEVEL: 'WARNING',
             CORS_ORIGINS: `http://127.0.0.1:${UI_PORT},http://localhost:${UI_PORT}` },
    },
    // Production build pointed at the test API (VITE_API_URL is baked in at build time), served by vite preview.
    { command: `npx vite build --outDir dist-e2e --emptyOutDir && npx vite preview --outDir dist-e2e --port ${UI_PORT} --strictPort --host 127.0.0.1`,
      url: `http://127.0.0.1:${UI_PORT}`, reuseExistingServer: false, timeout: 120_000, env: { VITE_API_URL: `http://127.0.0.1:${API_PORT}` } },
  ],
});
