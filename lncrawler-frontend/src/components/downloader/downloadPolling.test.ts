import { describe, expect, it } from 'vitest';
import {
  isDownloadFinished,
  isJobFinished,
  isSearchFinished,
  pollRetry,
  pollUntil,
} from './downloadPolling';

const serverError = { response: { status: 500 } };
const notFound = { response: { status: 404 } };

describe('pollRetry', () => {
  it('retries a transient failure while attempts remain', () => {
    expect(pollRetry(0, serverError)).toBe(true);
    expect(pollRetry(1, serverError)).toBe(true);
  });

  it('gives up after three attempts', () => {
    expect(pollRetry(2, serverError)).toBe(false);
  });

  it('never retries a 4xx, which is definitive', () => {
    expect(pollRetry(0, notFound)).toBe(false);
  });
});

describe('pollUntil', () => {
  const interval = pollUntil<{ done: boolean }>(2000, (value) => value.done);

  it('keeps polling at the interval while not finished', () => {
    expect(interval({ state: { status: 'success', data: { done: false } } })).toBe(2000);
  });

  it('stops once finished', () => {
    expect(interval({ state: { status: 'success', data: { done: true } } })).toBe(false);
  });

  it('stops when the query has failed', () => {
    expect(interval({ state: { status: 'error', data: undefined } })).toBe(false);
  });

  it('keeps polling until the first response arrives', () => {
    expect(interval({ state: { status: 'pending', data: undefined } })).toBe(2000);
  });
});

describe('finish predicates', () => {
  it('download ends on completion or failure only', () => {
    expect(isDownloadFinished({ download_completed: false, job_status: 'downloading' })).toBe(false);
    expect(isDownloadFinished({ download_completed: true, job_status: 'download_completed' })).toBe(true);
    expect(isDownloadFinished({ download_completed: false, job_status: 'failed' })).toBe(true);
  });

  it('search ends on completion, failure or an error message', () => {
    const searching = { search_completed: false, status: 'searching' as const, error: null };
    expect(isSearchFinished(searching)).toBe(false);
    expect(isSearchFinished({ ...searching, search_completed: true })).toBe(true);
    expect(isSearchFinished({ ...searching, status: 'failed' })).toBe(true);
    expect(isSearchFinished({ ...searching, error: 'boom' })).toBe(true);
  });

  it('job ends on completion or failure only', () => {
    expect(isJobFinished({ status: 'downloading' })).toBe(false);
    expect(isJobFinished({ status: 'download_completed' })).toBe(true);
    expect(isJobFinished({ status: 'failed' })).toBe(true);
  });
});
