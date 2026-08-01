import { defineConfig, devices } from '@playwright/test';

const browser = process.env.BROWSER || 'chromium';
const headless = (process.env.HEADLESS ?? 'true') !== 'false';
const timeout = Number(process.env.TEST_TIMEOUT_MS || 60000);

const deviceMap: Record<string, string> = {
  chromium: 'Desktop Chrome',
  chrome: 'Desktop Chrome',
  firefox: 'Desktop Firefox',
  webkit: 'Desktop Safari',
  safari: 'Desktop Safari',
};

export default defineConfig({
  // The backend points this at runs/<run-id>/tests via --config + testDir override.
  testDir: process.env.AUTOTEST_TEST_DIR || './tests',
  timeout,
  expect: { timeout: 15000 },
  fullyParallel: false,
  workers: Number(process.env.AUTOTEST_WORKERS || 1),
  retries: Number(process.env.AUTOTEST_RETRIES || 0),
  reporter: [['json', { outputFile: process.env.AUTOTEST_JSON_REPORT || 'results.json' }], ['list']],
  outputDir: process.env.AUTOTEST_OUTPUT_DIR || './test-results',
  use: {
    baseURL: process.env.BASE_URL,
    headless,
    viewport: { width: 1440, height: 900 },
    ignoreHTTPSErrors: true,
    actionTimeout: 15000,
    navigationTimeout: 30000,
    screenshot: 'only-on-failure',
    video: process.env.AUTOTEST_VIDEO === 'true' ? 'retain-on-failure' : 'off',
    trace: 'retain-on-failure',
    ...(deviceMap[browser] ? devices[deviceMap[browser]] : {}),
  },
});
