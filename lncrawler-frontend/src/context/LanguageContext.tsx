import React, { createContext, useContext, useState, useEffect, useCallback, useMemo } from 'react';
import { authService } from '@services/auth.service';
import { getAuthProfileRetrieveQueryKey, useAuthProfileRetrieve } from '../generated/api/endpoints/auth/auth';
import { queryClient } from '../queryClient';
import { availableLanguages } from '@utils/Misc';
import { AUTH_TOKEN_KEY, readLocalStorage, writeLocalStorage } from '@utils/storage';
import i18n, { isRtl } from '../i18n';
import {
    CONTENT_LANGUAGES_KEY,
    LANGUAGE_FILTER_KEY,
    UI_LANGUAGE_KEY,
    browserLanguages,
    getInitialContentLanguages,
    getInitialLanguageFilterEnabled,
    onlySupported,
    readStoredUiLanguage,
} from './languageInitial';

interface LanguageContextType {
    // Language the interface is displayed in (empty = follow the browser)
    uiLanguage: string;
    // Content languages to segregate the home page by (empty = no segregation)
    contentLanguages: string[];
    // Whether the home page is filtered by content languages at all
    languageFilterEnabled: boolean;
    setUiLanguage: (code: string) => void;
    setContentLanguages: (codes: string[]) => void;
    setLanguageFilterEnabled: (enabled: boolean) => void;
}

const LanguageContext = createContext<LanguageContextType>({
    uiLanguage: '',
    contentLanguages: [],
    languageFilterEnabled: true,
    setUiLanguage: () => {},
    setContentLanguages: () => {},
    setLanguageFilterEnabled: () => {},
});

export const useLanguage = () => useContext(LanguageContext);

interface ServerPreference {
    preferred_ui_language?: string;
    preferred_languages?: string[] | null;
    language_filter_enabled?: boolean;
}

export const LanguageProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
    // Anonymous defaults come from the browser; anything already stored wins.
    const [uiLanguage, setUiLanguageState] = useState<string>(() =>
        readStoredUiLanguage()
    );
    const [contentLanguages, setContentLanguagesState] = useState<string[]>(getInitialContentLanguages);
    const [languageFilterEnabled, setLanguageFilterEnabledState] = useState<boolean>(getInitialLanguageFilterEnabled);

    // Persist to localStorage on every change
    useEffect(() => {
        localStorage.setItem(UI_LANGUAGE_KEY, uiLanguage);
    }, [uiLanguage]);

    // Drive i18next and document direction from the chosen interface language.
    useEffect(() => {
        const resolved = uiLanguage || i18n.services.languageDetector?.detect() || undefined;
        void i18n.changeLanguage(resolved || undefined);
        const active = uiLanguage || (i18n.resolvedLanguage ?? '');
        document.documentElement.dir = isRtl(active) ? 'rtl' : 'ltr';
        document.documentElement.lang = active;
    }, [uiLanguage]);
    useEffect(() => {
        writeLocalStorage(CONTENT_LANGUAGES_KEY, contentLanguages);
    }, [contentLanguages]);
    useEffect(() => {
        writeLocalStorage(LANGUAGE_FILTER_KEY, languageFilterEnabled);
    }, [languageFilterEnabled]);

    // Reconcile with the account whenever a token appears (login, or reload
    // while logged in). The server is the source of truth for logged-in users.
    const [signedIn, setSignedIn] = useState<boolean>(() => authService.isAuthenticated());
    const accountQuery = useAuthProfileRetrieve({ query: { enabled: signedIn } });
    const accountProfile = accountQuery.data?.data;
    useEffect(() => {
        if (accountQuery.error) console.error('Failed to load language preferences:', accountQuery.error);
    }, [accountQuery.error]);
    useEffect(() => {
        if (!signedIn || !accountProfile) return;
        const profile: ServerPreference = accountProfile;
        const serverUi = profile.preferred_ui_language ?? '';
        const serverContent = onlySupported(profile.preferred_languages ?? []);
        const serverFilter = profile.language_filter_enabled ?? true;

        const hasServerPreference =
            !!serverUi || serverContent.length > 0 ||
            profile.language_filter_enabled === false;

        if (hasServerPreference) {
            // Adopt the account preferences
            setUiLanguageState(serverUi);
            setContentLanguagesState(serverContent);
            setLanguageFilterEnabledState(serverFilter);
            // Mirror synchronously so route loaders see them immediately.
            writeLocalStorage(CONTENT_LANGUAGES_KEY, serverContent);
            writeLocalStorage(LANGUAGE_FILTER_KEY, serverFilter);
        } else {
            // First login: seed the empty account from what the browser knew
            const localUi = readStoredUiLanguage();
            const localContent = onlySupported(
                readLocalStorage(CONTENT_LANGUAGES_KEY, browserLanguages())
            );
            const localFilter = readLocalStorage(LANGUAGE_FILTER_KEY, true);
            authService._updateProfile({
                [UI_LANGUAGE_KEY]: localUi,
                [CONTENT_LANGUAGES_KEY]: localContent,
                [LANGUAGE_FILTER_KEY]: localFilter,
            }).catch((e) => console.error('Failed to seed language preferences:', e));
        }
    }, [signedIn, accountProfile]);

    useEffect(() => {
        // Only a login in another tab matters here. This listener runs before AuthContext's, so the API
        // header must be synced first: a request without it gets a 401, which logs every tab out.
        const handleStorage = (event: StorageEvent) => {
            if (event.key !== AUTH_TOKEN_KEY) return;
            authService.syncAuthHeader();
            setSignedIn(authService.isAuthenticated());
            // A token change under the same account re-reads its preferences.
            void queryClient.invalidateQueries({ queryKey: getAuthProfileRetrieveQueryKey() });
        };
        window.addEventListener('storage', handleStorage);
        return () => window.removeEventListener('storage', handleStorage);
    }, []);

    const pushToServer = useCallback((payload: ServerPreference) => {
        if (!authService.isAuthenticated()) return;
        authService._updateProfile(payload).catch((e) =>
            console.error('Failed to save language preferences:', e)
        );
    }, []);

    const setUiLanguage = useCallback((code: string) => {
        const normalized = code && availableLanguages.includes(code) ? code : '';
        setUiLanguageState(normalized);
        // Guests have no separate content preference, so keep content languages
        // in step with the interface language (automatic = follow the browser).
        if (!authService.isAuthenticated()) {
            const next = normalized ? [normalized] : browserLanguages();
            setContentLanguagesState(next);
            writeLocalStorage(CONTENT_LANGUAGES_KEY, next);
        }
        pushToServer({ [UI_LANGUAGE_KEY]: normalized });
    }, [pushToServer]);

    const setContentLanguages = useCallback((codes: string[]) => {
        // Deduplicate, preserve order, drop unsupported codes
        const unique = onlySupported(codes.filter((c, i) => codes.indexOf(c) === i));
        setContentLanguagesState(unique);
        writeLocalStorage(CONTENT_LANGUAGES_KEY, unique);
        pushToServer({ [CONTENT_LANGUAGES_KEY]: unique });
    }, [pushToServer]);

    const setLanguageFilterEnabled = useCallback((enabled: boolean) => {
        setLanguageFilterEnabledState(enabled);
        writeLocalStorage(LANGUAGE_FILTER_KEY, enabled);
        pushToServer({ [LANGUAGE_FILTER_KEY]: enabled });
    }, [pushToServer]);

    const value = useMemo(
        () => ({
            uiLanguage,
            contentLanguages,
            languageFilterEnabled,
            setUiLanguage,
            setContentLanguages,
            setLanguageFilterEnabled,
        }),
        [
            uiLanguage,
            contentLanguages,
            languageFilterEnabled,
            setUiLanguage,
            setContentLanguages,
            setLanguageFilterEnabled,
        ]
    );

    return <LanguageContext.Provider value={value}>{children}</LanguageContext.Provider>;
};
