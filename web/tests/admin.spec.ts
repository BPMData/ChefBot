import { expect, test } from '@playwright/test';

// Matches CHEFBOT_ADMIN_KEY in playwright.config.ts (a test value, not a real key).
const key = 'playwright-admin-key-0123456789';

test('the admin key is checked, saved in this browser, sent with requests and can be turned off', async ({ page }) => {
  await page.goto('./');
  await expect(page.getByText('Admin', { exact: true })).toHaveCount(0);
  await page.getByRole('button', { name: 'Settings' }).click();

  await page.getByLabel('Admin key').fill(key + 'x');
  await page.getByRole('button', { name: 'Turn on admin mode' }).click();
  await expect(page.getByRole('alert')).toContainText('admin key');

  await page.getByLabel('Admin key').fill(key);
  await page.getByRole('button', { name: 'Turn on admin mode' }).click();
  await expect(page.getByText('Admin mode is on in this browser.')).toBeVisible();
  await expect(page.locator('.admin-badge')).toHaveText('Admin');

  await page.getByRole('button', { name: 'Back to recipes' }).click();
  await page.getByLabel('Ingredients', { exact: true }).fill('carrots');
  const post = page.waitForRequest((request) => request.url().endsWith('/api/jobs'));
  await page.getByRole('button', { name: 'Make a recipe' }).click();
  expect((await post).headers()['x-chefbot-admin']).toBe(key);
  await expect(page.getByRole('heading', { name: 'Cumin Carrots', level: 1 })).toBeVisible();

  await page.reload();
  await expect(page.locator('.admin-badge')).toBeVisible();
  await page.getByRole('button', { name: 'Settings' }).click();
  await page.getByRole('button', { name: 'Turn off admin mode' }).click();
  await expect(page.locator('.admin-badge')).toHaveCount(0);
  await expect(page.getByLabel('Admin key')).toBeVisible();
});
