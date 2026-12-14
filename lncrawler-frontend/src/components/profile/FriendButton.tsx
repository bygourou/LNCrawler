import React, { useState } from 'react';
import { Button, CircularProgress } from '@mui/material';
import PersonAddIcon from '@mui/icons-material/PersonAdd';
import PersonRemoveIcon from '@mui/icons-material/PersonRemove';
import CheckIcon from '@mui/icons-material/Check';
import { useTranslation } from 'react-i18next';
import { useFriendsRemoveDestroy, useFriendsRequestsRespondCreate, useFriendsRequestsSendCreate } from '../../generated/api/endpoints/friends/friends';
import { getUsersProfileRetrieveQueryOptions } from '../../generated/api/endpoints/users/users';
import { queryClient } from '../../queryClient';
import { useAuth } from '@context/AuthContext';
import { isFriendshipStatus, type FriendshipStatus } from '@models/user_types';
import { invalidateFriendshipQueries } from './profileQueries';

interface FriendButtonProps {
    username: string;
    initialStatus: FriendshipStatus;
    // The pending incoming friendship's id, as the public profile gives it
    friendshipId?: string | null;
}

const FriendButton: React.FC<FriendButtonProps> = ({ username, initialStatus, friendshipId }) => {
    const { t } = useTranslation();
    const { isAuthenticated } = useAuth();
    // Local status, so the button shows the new state while the profile refetches.
    const [status, setStatus] = useState<FriendshipStatus>(initialStatus);
    const sendRequest = useFriendsRequestsSendCreate({ mutation: { onSuccess: () => void invalidateFriendshipQueries() } });
    const removeFriend = useFriendsRemoveDestroy({ mutation: { onSuccess: () => void invalidateFriendshipQueries() } });
    const respond = useFriendsRequestsRespondCreate({ mutation: { onSuccess: () => void invalidateFriendshipQueries() } });
    const loading = sendRequest.isPending || removeFriend.isPending || respond.isPending;

    const handleClick = async () => {
        try {
            if (status === 'none') {
                const result = (await sendRequest.mutateAsync({ username })).data;
                setStatus(result.status === 'accepted' ? 'friends' : 'request_sent');
            } else if (status === 'friends' || status === 'request_sent') {
                await removeFriend.mutateAsync({ username });
                setStatus('none');
            } else if (status === 'request_received') {
                // Accepting requires the friendship id, which the public
                // profile carries directly; read the profile only when the
                // caller did not hand it over.
                const id = friendshipId ?? (await queryClient.fetchQuery(getUsersProfileRetrieveQueryOptions(username))).data.friendship_id;
                if (id) {
                    await respond.mutateAsync({ friendshipId: id, data: { action: 'accept' } });
                    setStatus('friends');
                }
            }
        } catch (error) {
            console.error('Friend action failed:', error);
            // The action may have landed server-side despite the error (or
            // been rejected because the status was already stale), so
            // refetch rather than leaving the button showing the old state.
            try {
                const profile = (await queryClient.fetchQuery({ ...getUsersProfileRetrieveQueryOptions(username), staleTime: 0 })).data;
                if (isFriendshipStatus(profile.friendship_status)) setStatus(profile.friendship_status);
            } catch (refreshError) {
                console.error('Failed to refresh friendship status:', refreshError);
            }
        }
    };

    if (!isAuthenticated || status === 'self') return null;

    const config: Record<Exclude<FriendshipStatus, 'self'>, { label: string; icon: React.ReactNode; variant: 'contained' | 'outlined' | 'text' }> = {
        none: { label: t('friends.addFriend'), icon: <PersonAddIcon />, variant: 'contained' },
        request_sent: { label: t('friends.requestSent'), icon: <PersonRemoveIcon />, variant: 'outlined' },
        request_received: { label: t('friends.acceptRequest'), icon: <CheckIcon />, variant: 'contained' },
        friends: { label: t('friends.unfriend'), icon: <PersonRemoveIcon />, variant: 'outlined' },
    };
    const { label, icon, variant } = config[status];

    return (
        <Button variant={variant} startIcon={loading ? <CircularProgress size={16} /> : icon} onClick={() => void handleClick()} disabled={loading}>
            {label}
        </Button>
    );
};

export default FriendButton;
