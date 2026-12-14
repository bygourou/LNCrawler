import api, { type ApiResponse } from './api';

// Orval fetch mutator (see orval.config.ts). Every generated call goes through
// here and is delegated to services/api.ts, so CSRF, auth headers, 401 handling
// and error reporting stay in one place.
//
// Contract:
// - Resolves to the envelope the generated code expects: { data, status, statusText, headers }.
//   A 204 resolves with data === null.
// - Non-2xx responses reject with the ApiError that api.ts throws
//   (message "Request failed with status code N", error.response = { data, status, statusText, headers }).
//   Callers narrow error.response.data with utils/apiError, as they do today.
// - Orval already serialises the query string into `url` (repeated keys for arrays), so it is passed through as-is.
// - A JSON body arrives JSON-encoded from Orval; it is decoded here because api.ts encodes bodies itself.
// - FormData bodies are passed through untouched; api.ts lets the browser set the multipart boundary.
// - Binary: a successful body with a non-text, non-JSON Content-Type resolves with data as a Blob
//   (api.ts picks the reader from Content-Type). The shared runtime does not pass the expected
//   type, so this decision is made by the response, not by the operation.

const decodeBody = (body: BodyInit | null | undefined): unknown => {
  if (body === undefined || body === null) return undefined;
  if (body instanceof FormData) return body;
  if (typeof body === 'string') return JSON.parse(body);
  throw new Error('orvalMutator: unsupported request body type (expected JSON or FormData)');
};

const toHeaderRecord = (headers: HeadersInit | undefined): Record<string, string> => {
  const record: Record<string, string> = {};
  // Content-Type is decided by api.ts (JSON, or none for FormData), so it is not forwarded.
  new Headers(headers).forEach((value, key) => {
    if (key.toLowerCase() !== 'content-type') record[key] = value;
  });
  return record;
};

const send = (
  method: string,
  url: string,
  body: unknown,
  headers: Record<string, string>,
): Promise<ApiResponse> => {
  const config = { headers };
  switch (method.toUpperCase()) {
    case 'GET':
      return api.get(url, config);
    case 'DELETE':
      return api.delete(url, config);
    case 'POST':
      return api.post(url, body, config);
    case 'PUT':
      return api.put(url, body, config);
    case 'PATCH':
      return api.patch(url, body, config);
    default:
      throw new Error(`orvalMutator: unsupported HTTP method ${method}`);
  }
};

export const orvalMutator = async <T>(
  url: string,
  init: RequestInit & { schema?: never },
  _meta: unknown,
): Promise<T> => {
  const response = await send(
    init.method ?? 'GET',
    url,
    decodeBody(init.body),
    toHeaderRecord(init.headers),
  );
  return response as T;
};
