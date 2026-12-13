import type { TFunction } from 'i18next';
import type { ApiError } from '@services/api';

// Every API error (non-2xx) body, per the backend contract: `detail` is the
// human message, `code` the machine code, `errors` the field validation
// messages (nested fields use dotted paths) and `context` extra data for
// specific codes (e.g. the unavailable-chapter info, the current reader
// settings slot on a revision conflict).
export interface ApiErrorBody {
  detail: string;
  code: string;
  errors?: Record<string, string[]>;
  context?: Record<string, unknown>;
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

// Narrows an unknown response body to the contract; anything else (a proxy
// page, a network failure, a legacy shape) is rejected so callers fall back
// to a translated message instead of reading phantom fields.
export const isApiErrorBody = (data: unknown): data is ApiErrorBody => {
  if (!isRecord(data)) return false;
  if (typeof data.detail !== 'string' || typeof data.code !== 'string') return false;
  if (data.errors !== undefined) {
    if (!isRecord(data.errors)) return false;
    const valid = Object.values(data.errors).every(
      (messages) => Array.isArray(messages) && messages.every((message) => typeof message === 'string'),
    );
    if (!valid) return false;
  }
  if (data.context !== undefined && !isRecord(data.context)) return false;
  return true;
};

// The error body of a thrown API error, when it follows the contract.
export const apiErrorBody = (err: unknown): ApiErrorBody | undefined => {
  const data = (err as ApiError | undefined)?.response?.data;
  return isApiErrorBody(data) ? data : undefined;
};

// The server's human-readable message (`detail`), if it sent one.
export const apiErrorMessage = (err: unknown): string | undefined =>
  apiErrorBody(err)?.detail || undefined;

// The server's machine-readable code, if it sent one.
export const apiErrorCode = (err: unknown): string | undefined =>
  apiErrorBody(err)?.code || undefined;

// Extra data attached to specific codes, narrowed by the caller's guard;
// a context that does not match the expected shape counts as no context.
export const apiErrorContext = <T>(
  err: unknown,
  isContext: (value: unknown) => value is T,
): T | undefined => {
  const context = apiErrorBody(err)?.context;
  return context !== undefined && isContext(context) ? context : undefined;
};

// First validation message per field, keyed by (possibly dotted) field path.
export const apiFieldErrors = (err: unknown): Record<string, string> => {
  const errors = apiErrorBody(err)?.errors;
  if (!errors) return {};
  const fields: Record<string, string> = {};
  for (const [field, messages] of Object.entries(errors)) {
    if (messages.length > 0) fields[field] = messages[0];
  }
  return fields;
};

// The server's message when it sent one, otherwise the translated fallback.
export const getApiErrorMessage = (err: unknown, t: TFunction, fallbackKey: string): string =>
  apiErrorMessage(err) || t(fallbackKey);

// A definitive 4xx client error: retrying the same request will not change
// the answer (unlike a network glitch or a 5xx), so pollers stop at once.
export const isClientError = (err: unknown): boolean => {
  const status = (err as ApiError | undefined)?.response?.status;
  return typeof status === 'number' && status >= 400 && status <= 499;
};
