import api from './api';
import { AUTH_TOKEN_KEY, AUTH_USER_KEY } from '../utils/storage';
import { execute } from '../generated/api/endpoints/client-config';
import {
  authChangePasswordCreate,
  authLoginCreate,
  authLogoutCreate,
  authProfilePartialUpdate,
  authRegisterCreate,
  getAuthProfilePartialUpdateUrl,
  getAuthRegisterCreateUrl,
  type authProfilePartialUpdateResponse,
  type authRegisterCreateResponse,
} from '../generated/api/endpoints/auth/auth';
import type {
  ChangePasswordRequest,
  LoginRequest,
  PatchedUserMeRequest,
  RegisterRequest,
  UserMe,
} from '../generated/api/model';

// Authentication service functions: the generated client plus the local session (token, user, header)
export const authService = {
  // Register a new user. A profile picture needs a multipart body; the generated JSON call cannot send one.
  register: async (userData: RegisterRequest) => {
    if (userData.profile_pic) {
      const formData = new FormData();
      formData.append('username', userData.username);
      formData.append('email', userData.email);
      formData.append('password', userData.password);
      formData.append('password2', userData.password2);
      formData.append('profile_pic', userData.profile_pic);

      const response = await execute<authRegisterCreateResponse>({
        url: getAuthRegisterCreateUrl(),
        method: 'POST',
        body: formData,
        contentType: 'multipart/form-data',
      });
      return response.data;
    }
    const response = await authRegisterCreate(userData);
    return response.data;
  },

  // Login user
  _login: async (credentials: LoginRequest) => {
    const response = await authLoginCreate(credentials);

    // Store the token in localStorage
    if (response.data.token) {
      localStorage.setItem(AUTH_TOKEN_KEY, response.data.token);
      localStorage.setItem(AUTH_USER_KEY, JSON.stringify(response.data.user));

      // Set token in axios defaults for future requests
      api.defaults.headers.common['Authorization'] = `Token ${response.data.token}`;
    }

    return response.data;
  },

  // Logout user
  _logout: async () => {
    try {
      // Revoke the token server-side before dropping it locally.
      await authLogoutCreate();
    } finally {
      // Clear auth data from storage regardless of the server response.
      localStorage.removeItem(AUTH_TOKEN_KEY);
      localStorage.removeItem(AUTH_USER_KEY);
      delete api.defaults.headers.common['Authorization'];
    }
  },

  // Update user profile. A file (picture or banner) needs a multipart body, where object values travel as JSON strings.
  _updateProfile: async (profileData: PatchedUserMeRequest) => {
    let response: authProfilePartialUpdateResponse;
    if (profileData.profile_pic || profileData.banner) {
      const formData = new FormData();

      Object.entries(profileData).forEach(([key, value]) => {
        if (value === undefined) return;
        if (value instanceof File) {
          formData.append(key, value);
        } else if (typeof value === 'object' && value !== null) {
          formData.append(key, JSON.stringify(value));
        } else {
          formData.append(key, String(value));
        }
      });

      response = await execute<authProfilePartialUpdateResponse>({
        url: getAuthProfilePartialUpdateUrl(),
        method: 'PATCH',
        body: formData,
        contentType: 'multipart/form-data',
      });
    } else {
      response = await authProfilePartialUpdate(profileData);
    }

    // Update stored user info
    if (response.data) {
      localStorage.setItem(AUTH_USER_KEY, JSON.stringify(response.data));
    }

    return response.data;
  },

  // Change password
  changePassword: async (passwordData: ChangePasswordRequest) => {
    const response = await authChangePasswordCreate(passwordData);

    // Update token if returned
    if (response.data.token) {
      localStorage.setItem(AUTH_TOKEN_KEY, response.data.token);
      api.defaults.headers.common['Authorization'] = `Token ${response.data.token}`;
    }

    return response.data;
  },

  // Helper method to check if user is authenticated
  isAuthenticated: () => {
    return !!localStorage.getItem(AUTH_TOKEN_KEY);
  },

  // Keep the shared API auth header in sync with localStorage. Needed for
  // cross-tab login/logout, where the storage event fires but this module's
  // in-memory `defaults` is stale.
  syncAuthHeader: () => {
    const token = localStorage.getItem(AUTH_TOKEN_KEY);
    if (token) {
      api.defaults.headers.common['Authorization'] = `Token ${token}`;
    } else {
      delete api.defaults.headers.common['Authorization'];
    }
  },

  // Helper method to get current user
  getCurrentUser: (): UserMe | null => {
    const userStr = localStorage.getItem(AUTH_USER_KEY);
    if (!userStr) return null;
    try {
      return JSON.parse(userStr);
    } catch {
      // A corrupted entry must not crash the app; drop it.
      localStorage.removeItem(AUTH_USER_KEY);
      return null;
    }
  },
};
