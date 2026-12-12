import { availableLanguages } from '@utils/Misc';
import { readLocalStorage } from '@utils/storage';

// Keys mirror the backend field names so a profile payload can be spread in.
export const UI_LANGUAGE_KEY = 'preferred_ui_language';
export const CONTENT_LANGUAGES_KEY = 'preferred_languages';
export const LANGUAGE_FILTER_KEY = 'language_filter_enabled';

export const onlySupported = (codes: string[]): string[] =>
    codes.filter((code) => availableLanguages.includes(code));

// Best-effort match of the browser's preferred languages to supported ones.
export const browserLanguages = (): string[] => {
    const candidates = [
        ...(navigator.languages ?? []),
        navigator.language,
    ].filter(Boolean);

    const matched: string[] = [];
    for (const candidate of candidates) {
        const base = candidate.toLowerCase().split('-')[0];
        if (availableLanguages.includes(base) && !matched.includes(base)) {
            matched.push(base);
        }
    }
    return matched;
};

// i18next's detector reads the UI-language key raw, so it is stored as a plain
// code (not JSON). Tolerate a legacy JSON-encoded value (e.g. '"fr"').
export const readStoredUiLanguage = (): string => {
    try {
        const raw = localStorage.getItem(UI_LANGUAGE_KEY);
        if (!raw) return '';
        let value = raw;
        try {
            const parsed = JSON.parse(raw);
            if (typeof parsed === 'string') value = parsed;
        } catch {
            // not JSON, use the raw value
        }
        return availableLanguages.includes(value) ? value : '';
    } catch {
        return '';
    }
};

// Initial preferences as they are first read from storage/browser. Exported so
// non-React callers (route loaders) can compute the exact same request key the
// provider seeds its state with.
export const getInitialContentLanguages = (): string[] =>
    onlySupported(readLocalStorage(CONTENT_LANGUAGES_KEY, browserLanguages()));

export const getInitialLanguageFilterEnabled = (): boolean =>
    readLocalStorage(LANGUAGE_FILTER_KEY, true);
