import { expect } from '@playwright/test';
import { landed, test } from './support';

// A phone, upright and sideways: what Safari there does with the page, as far as Chromium can stand in for it. Sideways
// a large phone is wider than 767 px and gets the desktop's layout.
test.use({ hasTouch: true, isMobile: true });

// An iPhone zooms the page onto a field whose text is under 16 px, a read-only one too, and leaves it zoomed.
for (const [width, height] of [
  [390, 844],
  [932, 430],
] as const)
  test(`on a ${width}×${height} touch screen the text in every field is 16 px`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height });
    for (const [path, name] of [
      ['/', '课程问题'],
      ['/course/CS-6140', '这门课的链接'],
      ['/coop', '搜索公司或职位'],
    ] as const) {
      await page.goto(path);
      const field = page.getByLabel(name);
      await expect(field, path).toBeAttached();
      expect(
        await field.evaluate((element) => getComputedStyle(element).fontSize),
        path,
      ).toBe('16px');
    }
  });

test('held sideways, text keeps its size and the sidebar scrolls to its end', async ({
  page,
}) => {
  await page.setViewportSize({ width: 932, height: 380 });
  await page.goto('/');
  await landed(page);
  // Without it Safari there enlarges the wide paragraphs, up to 1.7 times, and leaves the narrow ones.
  expect(
    await page.evaluate(() =>
      getComputedStyle(document.documentElement).getPropertyValue(
        'text-size-adjust',
      ),
    ),
  ).toBe('100%');
  const end = page.getByText(/课程数据可能滞后/);
  await expect(end).not.toBeInViewport({ ratio: 1 });
  await page.getByRole('navigation', { name: '主导航' }).hover();
  await page.mouse.wheel(0, 2000);
  await expect(end).toBeInViewport({ ratio: 1 });
});
