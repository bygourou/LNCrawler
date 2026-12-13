import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('./api', () => ({ default: { get: vi.fn(), put: vi.fn() } }));

import api from './api';
import readerSettingsService, { ReaderSettingsConflict, type RemoteReaderSettings } from './readerSettings.service';

const current: RemoteReaderSettings = {
  slot: 'desktop',
  data: { fontSize: 22 },
  schema_version: 1,
  revision: 5,
  updated_at: '2026-01-01T00:00:00Z',
};

const conflictError = (context: Record<string, unknown>) =>
  Object.assign(new Error('Request failed with status code 409'), {
    response: {
      status: 409,
      data: { detail: 'Settings changed on the server.', code: 'revision_conflict', context },
    },
  });

describe('readerSettingsService.putSlot', () => {
  beforeEach(() => {
    vi.mocked(api.put).mockReset();
  });

  it('returns the saved slot on success', async () => {
    vi.mocked(api.put).mockResolvedValue({ data: current, status: 200, statusText: 'OK', headers: new Headers() });
    await expect(readerSettingsService.putSlot('desktop', { fontSize: 24 }, 1, 3)).resolves.toEqual(current);
  });

  it('reads the current server slot from the 409 context', async () => {
    vi.mocked(api.put).mockRejectedValue(conflictError({ ...current }));
    const failure = await readerSettingsService.putSlot('desktop', {}, 1, 3).catch((err: unknown) => err);
    expect(failure).toBeInstanceOf(ReaderSettingsConflict);
    expect((failure as ReaderSettingsConflict).current).toEqual(current);
  });

  it('treats a {revision: null} context as no server copy', async () => {
    vi.mocked(api.put).mockRejectedValue(conflictError({ revision: null }));
    const failure = await readerSettingsService.putSlot('desktop', {}, 1, null).catch((err: unknown) => err);
    expect(failure).toBeInstanceOf(ReaderSettingsConflict);
    expect((failure as ReaderSettingsConflict).current).toBeNull();
  });

  it('treats a wrong-shape 409 context as no server copy', async () => {
    vi.mocked(api.put).mockRejectedValue(conflictError({ revision: 5, data: 'not settings' }));
    const failure = await readerSettingsService.putSlot('desktop', {}, 1, 3).catch((err: unknown) => err);
    expect(failure).toBeInstanceOf(ReaderSettingsConflict);
    expect((failure as ReaderSettingsConflict).current).toBeNull();
  });

  it('rethrows non-409 errors untouched', async () => {
    const boom = Object.assign(new Error('nope'), { response: { status: 500, data: {} } });
    vi.mocked(api.put).mockRejectedValue(boom);
    await expect(readerSettingsService.putSlot('desktop', {}, 1, 3)).rejects.toBe(boom);
  });
});
