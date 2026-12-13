import type { TFunction } from 'i18next';
import { describe, expect, it } from 'vitest';
import {
  apiErrorBody,
  apiErrorCode,
  apiErrorContext,
  apiErrorMessage,
  apiFieldErrors,
  getApiErrorMessage,
  isApiErrorBody,
  isClientError,
} from './apiError';

const t = ((key: string) => `translated:${key}`) as unknown as TFunction;

// Builds the error shape api.ts throws: an Error carrying the parsed body.
const apiError = (data: unknown, status = 400) =>
  Object.assign(new Error('Request failed'), { response: { data, status } });

const body = {
  detail: 'That did not work.',
  code: 'invalid',
  errors: {
    email: ['Enter a valid email address.', 'A second message.'],
    'profile.bio': ['Too long.'],
  },
  context: { chapter_id: 7 },
};

describe('apiErrorMessage / apiErrorCode', () => {
  it('reads detail and code from a contract body', () => {
    const err = apiError(body);
    expect(apiErrorMessage(err)).toBe('That did not work.');
    expect(apiErrorCode(err)).toBe('invalid');
  });

  it('does not read the legacy error/message keys', () => {
    expect(apiErrorMessage(apiError({ error: 'old shape' }))).toBeUndefined();
    expect(apiErrorMessage(apiError({ message: 'old shape' }))).toBeUndefined();
    expect(apiErrorMessage(apiError({ detail: 'no code key' }))).toBeUndefined();
  });
});

describe('apiFieldErrors', () => {
  it('keeps the first message per field, dotted paths included', () => {
    expect(apiFieldErrors(apiError(body))).toEqual({
      email: 'Enter a valid email address.',
      'profile.bio': 'Too long.',
    });
  });

  it('is empty when the body has no errors', () => {
    expect(apiFieldErrors(apiError({ detail: 'Nope.', code: 'not_found' }))).toEqual({});
    expect(apiFieldErrors(new Error('network'))).toEqual({});
  });
});

describe('apiErrorContext / apiErrorBody', () => {
  const isChapterContext = (value: unknown): value is { chapter_id: number } =>
    typeof value === 'object' &&
    value !== null &&
    typeof (value as { chapter_id?: unknown }).chapter_id === 'number';

  it('returns the context when it matches the caller guard', () => {
    const err = apiError({ ...body, code: 'chapter_unavailable' });
    expect(apiErrorContext(err, isChapterContext)).toEqual({ chapter_id: 7 });
    expect(apiErrorBody(err)?.code).toBe('chapter_unavailable');
  });

  it('treats a wrong-shape context as no context', () => {
    for (const context of [{ chapter_id: '7' }, { chapterId: 7 }, {}, { revision: null }]) {
      const err = apiError({ ...body, code: 'chapter_unavailable', context });
      expect(apiErrorContext(err, isChapterContext)).toBeUndefined();
    }
  });

  it('is undefined without a context', () => {
    expect(
      apiErrorContext(apiError({ detail: 'Nope.', code: 'not_found' }), isChapterContext),
    ).toBeUndefined();
  });
});

describe('malformed bodies', () => {
  const malformed: unknown[] = [
    null,
    undefined,
    'plain text',
    42,
    [],
    {},
    { detail: 42, code: 'invalid' },
    { detail: 'x', code: 'invalid', errors: { email: 'not an array' } },
    { detail: 'x', code: 'invalid', errors: { email: [42] } },
    { detail: 'x', code: 'invalid', context: 'not an object' },
  ];

  it('are rejected by the guard and every helper', () => {
    for (const data of malformed) {
      const err = apiError(data);
      expect(isApiErrorBody(data)).toBe(false);
      expect(apiErrorMessage(err)).toBeUndefined();
      expect(apiErrorCode(err)).toBeUndefined();
      expect(apiFieldErrors(err)).toEqual({});
      expect(apiErrorContext(err, (value): value is { chapter_id: number } =>
        typeof value === 'object' && value !== null && 'chapter_id' in value)).toBeUndefined();
    }
    expect(apiErrorMessage(null)).toBeUndefined();
    expect(apiErrorMessage('network down')).toBeUndefined();
  });

  it('accepts a minimal contract body', () => {
    expect(isApiErrorBody({ detail: 'x', code: 'not_found' })).toBe(true);
  });
});

describe('isClientError', () => {
  it('is true for 4xx statuses regardless of the body', () => {
    for (const status of [400, 401, 404, 409, 499]) {
      expect(isClientError(apiError(body, status))).toBe(true);
      expect(isClientError(apiError(null, status))).toBe(true);
    }
  });

  it('is false for 5xx, 3xx, network failures and non-errors', () => {
    for (const status of [200, 302, 399, 500, 503]) {
      expect(isClientError(apiError(body, status))).toBe(false);
    }
    expect(isClientError(new Error('network'))).toBe(false);
    expect(isClientError(null)).toBe(false);
    expect(isClientError(undefined)).toBe(false);
    expect(isClientError('network down')).toBe(false);
  });
});

describe('getApiErrorMessage', () => {
  it('prefers detail and falls back to the translated key', () => {
    expect(getApiErrorMessage(apiError(body), t, 'auth.loginFailed')).toBe('That did not work.');
    expect(getApiErrorMessage(new Error('network'), t, 'auth.loginFailed')).toBe('translated:auth.loginFailed');
    expect(getApiErrorMessage(apiError({ error: 'old shape' }), t, 'auth.loginFailed')).toBe(
      'translated:auth.loginFailed',
    );
  });
});
