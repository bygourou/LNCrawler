import React, { useState } from 'react';
import {
    Box,
    Typography,
    TextField,
    Autocomplete,
    Button,
    CircularProgress,
    Divider,
} from '@mui/material';
import PersonAddIcon from '@mui/icons-material/PersonAdd';
import { useTranslation } from 'react-i18next';
import { useAuth } from '@context/AuthContext';
import { useUsersSearchList } from '../../generated/api/endpoints/users/users';
import { useFriendsRequestsSendCreate } from '../../generated/api/endpoints/friends/friends';
import type { UserCompact } from '../../generated/api/model/userCompact';
import { useDebounce } from '@utils/useDebounce';
import FriendRequestsPanel from './FriendRequestsPanel';
import FriendsSection from './FriendsSection';
import { invalidateFriendshipQueries } from './profileQueries';

interface FriendsTabProps {
    username: string;
}

const FriendsTab: React.FC<FriendsTabProps> = ({ username }) => {
    const { t } = useTranslation();
    const { user } = useAuth();
    const isOwner = user?.username === username;

    const [search, setSearch] = useState('');
    const [selected, setSelected] = useState<UserCompact | null>(null);
    const debouncedSearch = useDebounce(search.trim());
    const searchActive = isOwner && debouncedSearch.length >= 2;
    const { data: found } = useUsersSearchList({ q: debouncedSearch }, { query: { enabled: searchActive } });
    const options: UserCompact[] = searchActive ? (found?.data ?? []) : [];
    const sendRequest = useFriendsRequestsSendCreate({ mutation: { onSuccess: () => void invalidateFriendshipQueries() } });

    const handleSend = async (selected: UserCompact | null) => {
        if (!selected) return;
        try {
            await sendRequest.mutateAsync({ username: selected.username });
            setSearch('');
            setSelected(null);
        } catch (err) {
            console.error('Error sending friend request:', err);
        }
    };

    return (
        <Box>
            {isOwner && (
                <>
                    <Typography variant="h6" gutterBottom>
                        {t('friends.addFriend')}
                    </Typography>
                    <Box sx={{ display: 'flex', gap: 1, alignItems: 'center', mb: 2 }}>
                        <Autocomplete
                            fullWidth
                            size="small"
                            options={options}
                            getOptionLabel={(option) => option.username}
                            isOptionEqualToValue={(option, value) => option.id === value.id}
                            value={selected}
                            inputValue={search}
                            onInputChange={(_, value) => setSearch(value)}
                            onChange={(_, value) => setSelected(value)}
                            renderInput={(params) => (
                                <TextField {...params} label={t('friends.searchUsers')} />
                            )}
                        />
                        <Button
                            variant="contained"
                            size="small"
                            startIcon={sendRequest.isPending ? <CircularProgress size={16} /> : <PersonAddIcon />}
                            disabled={!selected || sendRequest.isPending}
                            onClick={() => void handleSend(selected)}
                            sx={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                        >
                            {t('friends.sendRequest')}
                        </Button>
                    </Box>
                    <Divider sx={{ my: 2 }} />
                    <FriendRequestsPanel />
                    <Divider sx={{ my: 2 }} />
                </>
            )}
            <Typography variant="h6" gutterBottom>
                {t('friends.heading')}
            </Typography>
            <FriendsSection username={username} />
        </Box>
    );
};

export default FriendsTab;
