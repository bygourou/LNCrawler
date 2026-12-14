import React, { useState } from 'react';
import {
    Box,
    Typography,
    Avatar,
    Tabs,
    Tab,
    Button,
    CircularProgress,
    List,
    ListItem,
    ListItemAvatar,
    ListItemText,
    ListItemSecondaryAction,
} from '@mui/material';
import CheckIcon from '@mui/icons-material/Check';
import CloseIcon from '@mui/icons-material/Close';
import { useTranslation } from 'react-i18next';
import { friendsRequestsRespondCreate, friendsRequestsRetrieve } from '../../generated/api/endpoints/friends/friends';
import type { FriendshipPage } from '../../generated/api/model';
import { useAsync } from '@utils/useAsync';
import PageNav from '@components/common/PageNav';
import UserLink from './UserLink';

const FriendRequestsPanel: React.FC = () => {
    const { t } = useTranslation();
    const [direction, setDirection] = useState<'incoming' | 'outgoing'>('incoming');
    const [page, setPage] = useState(1);
    const { data, loading, reload } = useAsync<FriendshipPage>(
        async () => (await friendsRequestsRetrieve({ type: direction, page, page_size: 20 })).data,
        [direction, page],
    );
    const requests = data?.results ?? [];

    const handleRespond = async (id: string, action: 'accept' | 'decline') => {
        try {
            await friendsRequestsRespondCreate(id, { action });
            // Refilling from the previous page when this one emptied avoids
            // landing past the last page (a 404 now).
            if (requests.length === 1 && page > 1) setPage(page - 1);
            else reload();
        } catch (error) {
            console.error('Error responding to friend request:', error);
        }
    };

    const handleDirection = (value: 'incoming' | 'outgoing') => {
        setDirection(value);
        setPage(1);
    };

    return (
        <Box>
            <Typography variant="h6" gutterBottom>
                {t('friends.requests')}
            </Typography>
            <Tabs value={direction} onChange={(_, value) => handleDirection(value)} sx={{ mb: 2 }}>
                <Tab value="incoming" label={t('friends.incoming')} />
                <Tab value="outgoing" label={t('friends.outgoing')} />
            </Tabs>
            {loading ? (
                <Box sx={{ display: 'flex', justifyContent: 'center', py: 3 }}>
                    <CircularProgress />
                </Box>
            ) : requests.length === 0 ? (
                <Typography color="text.secondary">{t('friends.noRequests')}</Typography>
            ) : (
                <>
                <List>
                    {requests.map((request) => {
                        const other = direction === 'incoming' ? request.requester : request.addressee;
                        return (
                            <ListItem key={request.id} divider>
                                <ListItemAvatar>
                                    <Avatar src={other.profile_pic || undefined} alt={other.username}>
                                        {other.username[0]?.toUpperCase()}
                                    </Avatar>
                                </ListItemAvatar>
                                <ListItemText primary={<UserLink username={other.username} />} />
                                {direction === 'incoming' && (
                                    <ListItemSecondaryAction>
                                        <Button
                                            size="small"
                                            startIcon={<CheckIcon />}
                                            onClick={() => void handleRespond(request.id, 'accept')}
                                        >
                                            {t('friends.accept')}
                                        </Button>
                                        <Button
                                            size="small"
                                            color="error"
                                            startIcon={<CloseIcon />}
                                            onClick={() => void handleRespond(request.id, 'decline')}
                                        >
                                            {t('friends.decline')}
                                        </Button>
                                    </ListItemSecondaryAction>
                                )}
                            </ListItem>
                        );
                    })}
                </List>
                <PageNav page={page} totalPages={data?.total_pages ?? 1} onChange={setPage} sx={{ mt: 2 }} />
                </>
            )}
        </Box>
    );
};

export default FriendRequestsPanel;
