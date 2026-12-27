import { expect } from '@playwright/test';
import type { Page } from '@playwright/test';
import { box, test } from './support';

// R6, the user's choice of 10-29: below 1200 wide the course page shows the course first, and a screen reader reads it
// first; from 1200 wide the grid puts the conversation back on the left (SearchPage.module.css), which jsdom cannot
// lay out.

async function opened(page: Page) {
  await page.goto('/course/CS-6140');
  await expect(page.getByRole('region', { name: '课程详情' })).toBeVisible();
  return {
    course: page.getByRole('group', { name: 'CS 6140' }),
    questions: page.getByRole('region', { name: '课程问答' }),
  };
}

for (const width of [768, 1024] as const)
  test(`${width} wide: the course comes first, in the page and in its order`, async ({
    page,
  }, { project }) => {
    test.skip(project.name !== 'desktop', 'one run of each size');
    await page.setViewportSize({ width, height: 900 });
    const { course, questions } = await opened(page);
    expect(
      await course.evaluate(
        (panel, other) =>
          Boolean(
            other &&
            panel.compareDocumentPosition(other) &
              Node.DOCUMENT_POSITION_FOLLOWING,
          ),
        await questions.elementHandle(),
      ),
    ).toBe(true);
    expect((await box(course)).top).toBeLessThan((await box(questions)).top);
  });

// A phone's course page shows the course alone, as R1's layout does: the conversation is in the page, not shown.
test('on a phone the course is shown alone, in the first screen', async ({
  page,
}, { project }) => {
  test.skip(project.name !== 'phone', 'the phone’s width');
  const { course } = await opened(page);
  const conversation = page.locator('section[aria-label="课程问答"]');
  await expect(conversation).toBeAttached();
  await expect(conversation).toBeHidden();
  expect((await box(course)).top).toBeLessThan(
    await page.evaluate(() => innerHeight),
  );
});

test('1440 wide: the conversation on the left, the course on its right', async ({
  page,
}, { project }) => {
  test.skip(project.name !== 'desktop', 'the desktop’s width');
  const { course, questions } = await opened(page);
  const left = await box(questions);
  const right = await box(course);
  expect(left.right).toBeLessThanOrEqual(right.left + 1);
  expect(Math.abs(left.top - right.top)).toBeLessThan(40);
});

// Letting go of the mouse on a selection drops it, after the click event. Chromium does so from the second click on;
// Safari on the first one too, on what focus has just selected (bugs.webkit.org 22691).
test('each click on the share box leaves the whole link selected, and the focus where it goes next', async ({
  page,
}) => {
  await opened(page);
  await page.getByText('分享这门课').click();
  const link = page.getByLabel('这门课的链接');
  await expect(link).toHaveValue(/^http.*\/course\/CS-6140$/);
  for (let click = 1; click <= 2; click += 1) {
    // Apart from each other: two at once would be a double click, which selects a word.
    await link.click({ delay: 50 });
    await page.waitForTimeout(600);
    expect(
      await link.evaluate((field: HTMLInputElement) =>
        field.value.slice(field.selectionStart ?? 0, field.selectionEnd ?? 0),
      ),
      `click ${click}`,
    ).toBe(await link.inputValue());
  }
  expect(
    await link.evaluate(async (field: HTMLInputElement) => {
      field.click();
      const next = field.closest('details')?.querySelector('summary');
      next?.focus();
      await new Promise((done) => setTimeout(done, 50));
      return document.activeElement === next;
    }),
  ).toBe(true);
});
