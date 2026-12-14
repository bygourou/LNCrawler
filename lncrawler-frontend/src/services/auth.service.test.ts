import { beforeEach, describe, expect, it, vi } from 'vitest';
import { authService } from './auth.service';

// api.ts sends a CSRF fetch on import, so the stub is installed before the module loads
const { fetchMock } = vi.hoisted(() => {
  const fetchMock = vi.fn<typeof fetch>();
  globalThis.fetch = fetchMock;
  return { fetchMock };
});

const urlOf = (input: RequestInfo | URL) =>
  typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;

// The request sent to the backend, skipping the CSRF preflight
const sentRequest = () => {
  const sent = fetchMock.mock.calls.filter(([input]) => !urlOf(input).endsWith('/csrf-token/'));
  const call = sent[sent.length - 1];
  if (!call) throw new Error('no request was sent');
  return { url: urlOf(call[0]), init: call[1] ?? {} };
};

const json = (body: unknown) =>
  new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } });

describe('authService multipart calls', () => {
  beforeEach(() => {
    fetchMock.mockReset();
    fetchMock.mockImplementation(() => Promise.resolve(json({ id: 1 })));
    // Unsafe methods need a CSRF token; set it so no preflight is sent
    document.cookie = 'csrftoken=test-token';
  });

  it('register sends the profile picture as multipart with the form fields', async () => {
    const picture = new File(['png'], 'pic.png', { type: 'image/png' });

    await authService.register({
      username: 'em',
      email: 'em@example.test',
      password: 'secret',
      password2: 'secret',
      profile_pic: picture,
    });

    const { url, init } = sentRequest();
    expect(url).toMatch(/\/auth\/register\/$/);
    expect(init.method).toBe('POST');
    expect(init.headers).not.toHaveProperty('Content-Type');

    const form = init.body;
    if (!(form instanceof FormData)) throw new Error('register body is not FormData');
    expect(form.get('username')).toBe('em');
    expect(form.get('email')).toBe('em@example.test');
    expect(form.get('password')).toBe('secret');
    expect(form.get('password2')).toBe('secret');
    const sentPicture = form.get('profile_pic');
    expect(sentPicture).toBeInstanceOf(File);
    expect(sentPicture instanceof File ? sentPicture.name : null).toBe('pic.png');
  });

  it('profile update sends a picture as multipart PATCH, with object fields as JSON strings', async () => {
    const picture = new File(['png'], 'pic.png', { type: 'image/png' });

    await authService._updateProfile({ bio: 'hello', preferred_languages: ['en', 'fr'], profile_pic: picture });

    const { url, init } = sentRequest();
    expect(url).toMatch(/\/auth\/profile\/$/);
    expect(init.method).toBe('PATCH');
    expect(init.headers).not.toHaveProperty('Content-Type');

    const form = init.body;
    if (!(form instanceof FormData)) throw new Error('profile body is not FormData');
    expect(form.get('bio')).toBe('hello');
    expect(form.get('preferred_languages')).toBe('["en","fr"]');
    expect(form.get('profile_pic')).toBeInstanceOf(File);
  });
});
