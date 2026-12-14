import React, { createContext, useContext, useState, useEffect } from 'react';
import { authService } from '../services/auth.service';
import { getAuthProfileRetrieveQueryOptions } from '../generated/api/endpoints/auth/auth';
import type { UserMe } from '../generated/api/model';
import { AUTH_TOKEN_KEY, AUTH_USER_KEY } from '../utils/storage';
import { queryClient, resetServerState } from '../queryClient';

interface AuthContextType {
  isAuthenticated: boolean;
  user: UserMe | null;
  login: (username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  refreshUser: () => Promise<void>;
  updateProfile: (profileData: Parameters<typeof authService._updateProfile>[0]) => Promise<void>;
}

const AuthContext = createContext<AuthContextType>({
  isAuthenticated: false,
  user: null,
  login: async () => {},
  logout: async () => {},
  refreshUser: async () => {},
  updateProfile: async () => {},
});

export const useAuth = () => useContext(AuthContext);

// The id of the user stored in a raw AUTH_USER_KEY value, or null when there is none.
const storedUserId = (raw: string | null): unknown => {
  if (!raw) return null;
  try {
    return (JSON.parse(raw) as { id?: unknown } | null)?.id ?? null;
  } catch {
    return null;
  }
};

export const AuthProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [isAuthenticated, setIsAuthenticated] = useState<boolean>(false);
  const [user, setUser] = useState<UserMe | null>(null);

  const checkAuthStatus = () => {
    const isLoggedIn = authService.isAuthenticated();
    // Keep the API auth header in sync (covers cross-tab login/logout).
    authService.syncAuthHeader();
    setIsAuthenticated(isLoggedIn);

    if (isLoggedIn) {
      setUser(authService.getCurrentUser());
    } else {
      setUser(null);
    }
  };

  useEffect(() => {
    checkAuthStatus();

    // Listen for storage events (for when user logs in/out in another tab)
    const handleStorage = (event: StorageEvent) => {
      if (event.key !== AUTH_TOKEN_KEY && event.key !== AUTH_USER_KEY) return;
      // A profile save rewrites the user key with the same account: only a new token or user id resets the cache.
      const accountChanged = event.key === AUTH_TOKEN_KEY
        ? event.oldValue !== event.newValue
        : storedUserId(event.oldValue) !== storedUserId(event.newValue);
      // Sync the auth header first: the reset refetches under it.
      checkAuthStatus();
      if (accountChanged) void resetServerState();
    };
    window.addEventListener('storage', handleStorage);

    return () => {
      window.removeEventListener('storage', handleStorage);
    };
  }, []);

  const login = async (username: string, password: string) => {
    await authService._login({ username, password });
    checkAuthStatus();
    void resetServerState();
  };

  const logout = async () => {
    setIsAuthenticated(false);
    setUser(null);
    try {
      await authService._logout();
    } finally {
      // The token is gone once _logout returns (even when the server call failed), so the refetch runs anonymously.
      void resetServerState();
    }
  };

  const refreshUser = async () => {
    if (isAuthenticated) {
      try {
        // Read through the query cache, bypassing its freshness window so the user is current.
        const userData = (await queryClient.fetchQuery({ ...getAuthProfileRetrieveQueryOptions(), staleTime: 0 })).data;
        setUser(userData);
        localStorage.setItem(AUTH_USER_KEY, JSON.stringify(userData));
      } catch (error) {
        console.error('Error refreshing user data:', error);
      }
    }
  };

  const updateProfile = async (profileData: Parameters<typeof authService._updateProfile>[0]) => {
    try {
      const updatedUser = await authService._updateProfile(profileData);
      setUser(updatedUser);
      localStorage.setItem(AUTH_USER_KEY, JSON.stringify(updatedUser));
    }
    catch (error) {
      console.error('Error updating profile:', error);
      throw error;
    }
  }

  return (
    <AuthContext.Provider value={{ isAuthenticated, user, login, logout, refreshUser, updateProfile }}>
      {children}
    </AuthContext.Provider>
  );
};
