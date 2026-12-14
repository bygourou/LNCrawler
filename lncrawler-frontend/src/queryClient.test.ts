import { afterEach, describe, expect, it, vi } from 'vitest';
import { QueryObserver } from '@tanstack/react-query';
import { queryClient, resetServerState, shouldRetry } from './queryClient';

const apiError = (status: number) => Object.assign(new Error(`HTTP ${status}`), { response: { status } });

describe('shouldRetry', () => {
  it.each([400, 401, 403, 404, 409, 422, 429])('never retries a %i', (status) => {
    expect(shouldRetry(0, apiError(status))).toBe(false);
  });

  it.each([500, 502, 503])('retries a %i once', (status) => {
    expect(shouldRetry(0, apiError(status))).toBe(true);
    expect(shouldRetry(1, apiError(status))).toBe(false);
  });

  it('retries a network failure (no response) once', () => {
    expect(shouldRetry(0, new TypeError('Failed to fetch'))).toBe(true);
    expect(shouldRetry(1, new TypeError('Failed to fetch'))).toBe(false);
  });

  it('retries a non-object rejection once', () => {
    expect(shouldRetry(0, undefined)).toBe(true);
    expect(shouldRetry(0, 'boom')).toBe(true);
  });
});

describe('resetServerState', () => {
  afterEach(() => queryClient.clear());

  it('drops inactive queries and refetches a mounted one under the new session', async () => {
    let session = 'old';
    const observer = new QueryObserver(queryClient, { queryKey: ['test', 'mounted'], queryFn: () => Promise.resolve(session), staleTime: 30_000 });
    const unsubscribe = observer.subscribe(() => {});
    await vi.waitFor(() => expect(observer.getCurrentResult().data).toBe('old'));
    await queryClient.fetchQuery({ queryKey: ['test', 'idle'], queryFn: () => Promise.resolve('idle') });

    session = 'new';
    await resetServerState();

    expect(observer.getCurrentResult().data).toBe('new');
    expect(queryClient.getQueryData(['test', 'idle'])).toBeUndefined();
    unsubscribe();
  });
});
