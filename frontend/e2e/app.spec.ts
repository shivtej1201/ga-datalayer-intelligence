import { expect, test } from '@playwright/test';

const SITE = 'http://127.0.0.1:8766';
const FIXTURES = ['normal', 'ecommerce', 'param_mismatch', 'click', 'malformed_ecommerce', 'missing_ga', 'dangerous', 'gtag_direct'];

test.describe.configure({ mode: 'serial' });

test('URL import, job start and live status without refresh', async ({ page }) => {
  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'GA Data Layer Command Center' })).toBeVisible();
  await page.getByLabel('URLs to audit').fill(FIXTURES.map(f => `${SITE}/${f}.html`).join('\n') + `\n${SITE}/normal.html#dup\nnot a url`);
  await page.getByTestId('run').click();
  await expect(page.getByTestId('notice')).toContainText('8 accepted');
  await expect(page.getByTestId('notice')).toContainText('1 duplicates');
  await expect(page.getByTestId('notice')).toContainText('1 invalid');
  const panel = page.getByTestId('job-panel');
  await expect(panel).toBeVisible();
  // the panel updates over SSE: no reload is performed anywhere in this test
  await expect(panel.locator('.badge')).toHaveText(/COMPLETED|PARTIAL/, { timeout: 90_000 });
  await expect(panel).toContainText('8/8 processed');
  await expect(page.locator('.metric').filter({ hasText: 'DATA LAYER EVENTS' })).not.toContainText(/^0$/);
});

test('CSV import reports counts', async ({ page }) => {
  await page.goto('/');
  const csv = 'url\nhttps://csv-e2e.example/a\nhttps://CSV-E2E.example/a/\n\njavascript:alert(1)\nhttps://csv-e2e.example/b\n';
  await page.getByTestId('csv-input').setInputFiles({ name: 'urls.csv', mimeType: 'text/csv', buffer: Buffer.from(csv) });
  await expect(page.getByTestId('notice')).toContainText('urls.csv: 2 accepted · 1 duplicates · 1 invalid · 1 blank');
});

test('event mapping table with server-side filter', async ({ page }) => {
  await page.goto('/#mapping');
  const body = page.getByTestId('vbody');
  await expect(body.getByText('view_item_list').first()).toBeVisible();
  await page.getByLabel('Status').selectOption('PARAMETER_MISMATCH');
  await expect(body.locator('.badge').first()).toHaveText('PARAMETER_MISMATCH');
  await expect(body.locator('.badge', { hasText: /^MATCHED$/ })).toHaveCount(0);
  await page.getByLabel('Filter events…').fill('add_to');
  await expect(body.getByText('add_to_cart').first()).toBeVisible();
});

test('page audit -> page detail tabs load independently', async ({ page }) => {
  await page.goto('/#pages');
  await page.getByLabel('Filter by URL or title…').fill('param_mismatch');
  await page.getByTestId('vbody').getByText('param_mismatch.html').click();
  await expect(page).toHaveURL(/#page-\d+/);
  await expect(page.getByText('PAGE DETAIL')).toBeVisible();
  await expect(page.getByText(/Why this page scores/)).toBeVisible();
  await page.getByRole('tab', { name: 'Parameters' }).click();
  const panel = page.getByRole('tabpanel').filter({ hasText: 'PARAMETERS' });
  await expect(panel.locator('.badge', { hasText: 'VALUE_MISMATCH' }).first()).toBeVisible();
  await expect(panel.locator('.badge', { hasText: 'MISSING_IN_GA' }).first()).toBeVisible();
  await page.getByRole('tab', { name: 'Timeline' }).click();
  const tl = page.getByRole('tabpanel').filter({ hasText: 'RUNTIME TIMELINE' });
  for (const t of ['NAVIGATION_START', 'DATA_LAYER', 'GA4_REQUEST', 'CORRELATION']) await expect(tl.getByText(t, { exact: true }).first()).toBeVisible();
  await page.getByRole('tab', { name: 'Issues' }).click();
  await expect(page.getByText('GA_PARAMETER_VALUE_MISMATCH').first()).toBeVisible();
  await page.getByRole('button', { name: 'Show evidence' }).first().click();
  await expect(page.locator('.evidence').first()).toBeVisible();
  await page.getByRole('button', { name: '← Back' }).click();
  await expect(page).toHaveURL(/#pages/);
});

test('issue filtering by severity', async ({ page }) => {
  await page.goto('/#issues');
  await page.getByRole('button', { name: /CRITICAL/ }).click();
  const body = page.getByTestId('vbody');
  await expect(body.locator('.badge').first()).toHaveText('CRITICAL');
  const sev = await body.locator('.badge').allTextContents();
  expect(new Set(sev)).toEqual(new Set(['CRITICAL']));
  await expect(body.getByText('TRANSACTION_ID_MISSING')).toBeVisible();
});

test('CSV export downloads', async ({ page }) => {
  await page.goto('/#report');
  await expect(page.getByTestId('report')).toContainText('Data Layer coverage');
  const [dl] = await Promise.all([page.waitForEvent('download'), page.getByRole('link', { name: 'Event Mapping' }).click()]);
  expect(dl.suggestedFilename()).toBe('mappings.csv');
  const text = await (await dl.createReadStream()).toArray().then(c => Buffer.concat(c).toString());
  expect(text.split('\n')[0]).toContain('dl_event_name');
  expect(text.split('\n').length).toBeGreaterThan(3);
});

test('jobs view lists the job', async ({ page }) => {
  await page.goto('/#jobs');
  await expect(page.getByTestId('vbody').locator('.badge').first()).toHaveText(/COMPLETED|PARTIAL/);
});

for (const width of [390, 768]) {
  test(`responsive layout at ${width}px has no horizontal overflow`, async ({ page }) => {
    await page.setViewportSize({ width, height: 860 });
    for (const view of ['overview', 'mapping', 'pages', 'issues', 'report']) {
      await page.goto('/#' + view);
      await page.waitForLoadState('networkidle');
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      expect(overflow, `${view} overflows by ${overflow}px`).toBeLessThanOrEqual(0);
    }
  });
}

test('error state is shown when the API is unreachable', async ({ page }) => {
  await page.route('**/api/audit/summary', r => r.abort());
  await page.goto('/');
  await expect(page.getByRole('alert').first()).toBeVisible();
});
