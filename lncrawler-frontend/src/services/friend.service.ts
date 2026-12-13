import api from './api';
import { FriendRequest } from '@models/user_types';

const friendService = {
  // Friend requests: incoming (default) or outgoing
  listRequests: async (direction: 'incoming' | 'outgoing' = 'incoming'): Promise<FriendRequest[]> => {
    const response = await api.get('/friends/requests/', { params: { type: direction } });
    return response.data;
  },

  sendRequest: async (username: string): Promise<FriendRequest> => {
    const response = await api.post(`/friends/requests/${encodeURIComponent(username)}/send/`);
    return response.data;
  },

  // Accepting returns the accepted friendship; declining deletes the request (empty 204).
  respond: async (friendshipId: string, action: 'accept' | 'decline'): Promise<FriendRequest | undefined> => {
    const response = await api.post(`/friends/requests/${friendshipId}/respond/`, { action });
    return action === 'accept' ? response.data : undefined;
  },

  removeFriend: async (username: string): Promise<void> => {
    await api.delete(`/friends/${encodeURIComponent(username)}/remove/`);
  },
};

export { friendService };
