import React, { useState } from 'react';
import { Button, CircularProgress } from '@mui/material';
import PersonAddIcon from '@mui/icons-material/PersonAdd';
import PersonRemoveIcon from '@mui/icons-material/PersonRemove';
import CheckIcon from '@mui/icons-material/Check';
import { useTranslation } from 'react-i18next';
import { friendsRemoveDestroy, friendsRequestsRespondCreate, friendsRequestsSendCreate } from '../../generated/api/endpoints/friends/friends';
import { usersProfileRetrieve } from '../../generated/api/endpoints/users/users';
import { useAuth } from '@context/AuthContext';
import { isFriendshipStatus, type FriendshipStatus } from '@models/user_types';

interface FriendButtonProps {
    username: string;
    initialStatus: FriendshipStatus;
    // The pending incoming friendship's id, as the public profile gives it
    friendshipId?: string | null;
    onStatusChange?: (status: FriendshipStatus) => void;
}

const FriendButton: React.FC<FriendButtonProps> = ({ username, initialStatus, friendshipId, onStatusChange }) => {
    const { t } = useTranslation();
    const { isAuthenticated } = useAuth();
    const [status, setStatus] = useState<FriendshipStatus>(initialStatus);
    const [loading, setLoading] = useState(false);

    const update = (next: FriendshipStatus) => {
        setStatus(next);
        onStatusChange?.(next);
    };

    const handleClick = async () => {
        setLoading(true);
        try {
            if (status === 'none') {
                const result = (await friendsRequestsSendCreate(username)).data;
                update(result.status === 'accepted' ? 'friends' : 'request_sent');
            } else if (status === 'friends' || status === 'request_sent') {
                await friendsRemoveDestroy(username);
                update('none');
            } else if (status === 'request_received') {
                // Accepting requires the friendship id, which the public
                // profile carries directly; fetch the profile only when the
                // caller did not hand it over.
                const id = friendshipId ?? (await usersProfileRetrieve(username)).data.friendship_id;
                if (id) {
                    await friendsRequestsRespondCreate(id, { action: 'accept' });
                    update('friends');
                }
            }
        } catch (error) {
            console.error('Friend action failed:', error);
            // The action may have landed server-side despite the error (or
            // been rejected because the status was already stale), so
            // refetch rather than leaving the button showing the old state.
            try {
                const profile = (await usersProfileRetrieve(username)).data;
                if (isFriendshipStatus(profile.friendship_status)) update(profile.friendship_status);
            } catch (refreshError) {
                console.error('Failed to refresh friendship status:', refreshError);
            }
        } finally {
            setLoading(false);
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
