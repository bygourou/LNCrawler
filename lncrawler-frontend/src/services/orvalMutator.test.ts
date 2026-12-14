import { beforeEach, describe, expect, it, vi } from 'vitest';
import { API_BASE_URL } from './config';
import { orvalMutator } from './orvalMutator';
import { downloadSourceEpub, novelsSearchRetrieve } from '../generated/api/endpoints/novels/novels';

// api.ts sends a CSRF fetch on import, so the stub is installed before the module loads
const { fetchMock } = vi.hoisted(() => {
  const fetchMock = vi.fn<typeof fetch>();
  globalThis.fetch = fetchMock;
  return { fetchMock };
});

const META = { errorResponses: [] };

// The request sent to the backend, skipping any CSRF preflight
const urlOf = (input: RequestInfo | URL) =>
  typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;

const sentRequest = () => {
  const sent = fetchMock.mock.calls.filter(([input]) => !urlOf(input).endsWith('/csrf-token/'));
  const call = sent[sent.length - 1];
  if (!call) throw new Error('no request was sent');
  return { url: urlOf(call[0]), init: call[1] as RequestInit };
};

const isBlob = (value: unknown): value is Blob => Object.prototype.toString.call(value) === '[object Blob]';

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });

describe('orvalMutator', () => {
  beforeEach(() => {
    fetchMock.mockReset();
    fetchMock.mockImplementation(() => Promise.resolve(new Response(null, { status: 200 })));
    // Unsafe methods need a CSRF token; set it so no preflight is sent
    document.cookie = 'csrftoken=test-token';
  });

  it('resolves a 204 with data null', async () => {
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }));

    const res = await orvalMutator<{ data: unknown; status: number }>('/auth/logout/', { method: 'POST' }, META);

    expect(res).toMatchObject({ data: null, status: 204 });
  });

  it('decodes a JSON body and sends it once, not double-encoded', async () => {
    fetchMock.mockResolvedValueOnce(json({ token: 'abc' }));

    const res = await orvalMutator<{ data: { token: string }; status: number }>(
      '/auth/login/',
      {
        method: 'POST',
        body: '{"username":"em","password":"x"}',
        headers: { 'Content-Type': 'application/json' },
      },
      META,
    );

    expect(res).toMatchObject({ data: { token: 'abc' }, status: 200 });
    const { url, init } = sentRequest();
    expect(url).toBe(`${API_BASE_URL}/auth/login/`);
    expect(init.body).toBe('{"username":"em","password":"x"}');
    expect(init.headers).toMatchObject({ 'Content-Type': 'application/json', 'X-CSRFToken': 'test-token' });
  });

  it('rejects a 4xx with the api.ts error contract', async () => {
    fetchMock.mockResolvedValueOnce(json({ detail: 'Invalid credentials', code: 'invalid_credentials' }, 400));

    await expect(orvalMutator('/auth/login/', { method: 'POST', body: '{}' }, META)).rejects.toMatchObject({
      message: 'Request failed with status code 400',
      response: { status: 400, data: { detail: 'Invalid credentials', code: 'invalid_credentials' } },
    });
  });

  it('passes FormData through without a Content-Type', async () => {
    fetchMock.mockResolvedValueOnce(json({ ok: true }));
    const form = new FormData();
    form.append('file', new Blob(['csv']), 'list.csv');

    await orvalMutator(
      '/imports/novelupdates/parse/',
      { method: 'POST', body: form, headers: { 'Content-Type': 'multipart/form-data' } },
      META,
    );

    const { init } = sentRequest();
    expect(init.body).toBe(form);
    expect(init.headers).not.toHaveProperty('Content-Type');
  });

  it('keeps repeated query params as separate keys', async () => {
    fetchMock.mockResolvedValueOnce(json({ count: 0, results: [] }));

    await novelsSearchRetrieve({ languages: ['en', 'fr'] });

    const { url, init } = sentRequest();
    expect(new URL(url).searchParams.getAll('languages')).toEqual(['en', 'fr']);
    expect(init.method).toBe('GET');
    expect(init.headers).not.toHaveProperty('Content-Type');
  });

  it('returns a binary body (EPUB) as a Blob through the generated client', async () => {
    const epub = new Uint8Array([0x50, 0x4b, 0x03, 0x04]);
    fetchMock.mockResolvedValueOnce(
      new Response(epub, { status: 200, headers: { 'content-type': 'application/epub+zip' } }),
    );

    const res = await downloadSourceEpub('novel-slug', 'source-slug');

    expect(res.status).toBe(200);
    // jsdom and Node keep separate Blob classes, so instanceof fails here; check the tag instead
    if (!isBlob(res.data)) throw new Error('expected a Blob');
    expect(res.data.size).toBe(epub.length);
    expect(new Uint8Array(await res.data.arrayBuffer())).toEqual(epub);
  });

  it('still rejects a 2xx text body as non-JSON', async () => {
    fetchMock.mockResolvedValueOnce(
      new Response('<html>proxy page</html>', { status: 200, headers: { 'content-type': 'text/html' } }),
    );

    await expect(orvalMutator('/auth/profile/', { method: 'GET' }, META)).rejects.toThrow(
      'Unexpected non-JSON response (status 200)',
    );
  });
});
