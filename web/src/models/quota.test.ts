import { expect, it } from 'vitest';
import { ApiError, apiErrorMessage } from '../api/client';
import { chatFailureMessage, UNKNOWN_FAILURE } from './chatFailure';

it('explains the shared guest allowance and when to reload first', () => {
  for (const [status, errorType] of [
    [429, 'guest_rate_limited'],
    [503, 'guest_busy'],
  ] as const) {
    for (const retryAfter of [null, 3]) {
      const expected = retryAfter
        ? '没登录的人合用一份名额，这会儿满了。请 3 秒后再试，或者登录后再问；要是页面上还显示着你的名字，先刷新网页再登录。'
        : '没登录的人合用一份名额，这会儿满了。请稍后再试，或者登录后再问；要是页面上还显示着你的名字，先刷新网页再登录。';
      const details = { errorType, retryAfter };
      expect(
        chatFailureMessage({ ...UNKNOWN_FAILURE, status, ...details }),
      ).toBe(expected);
    }
  }
});

it('keeps the timeout advice for a server deadline', () => {
  const errorType = 'request_timeout';
  const expected = '请求超时，处理可能仍在进行；请稍后手动重试，避免重复提交。';
  expect(apiErrorMessage(new ApiError(504, { errorType }))).toBe(expected);
  expect(
    chatFailureMessage({ ...UNKNOWN_FAILURE, status: 504, errorType }),
  ).toBe(expected);
});
