import React, { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
    Box,
    Typography,
    TextField,
    Autocomplete,
    Avatar,
    Chip,
    Alert,
    CircularProgress,
} from '@mui/material';
import CloseIcon from '@mui/icons-material/Close';
import BookIcon from '@mui/icons-material/Book';
import { useTranslation } from 'react-i18next';
import { novelService } from '@services/novel.service';
import { useUsersProfilePinnedCreate, useUsersProfilePinnedDestroy } from '../../generated/api/endpoints/users/users';
import type { NovelCard } from '../../generated/api/model';
import { getNovelDisplayTitle } from '@utils/Misc';
import { invalidateProfileQueries } from './profileQueries';

const MAX_PINNED = 6;

interface PinnedNovelsPickerProps {
    username: string;
    pinnedNovels: readonly NovelCard[];
}

const PinnedNovelsPicker: React.FC<PinnedNovelsPickerProps> = ({ username, pinnedNovels }) => {
    const { t } = useTranslation();
    const [term, setTerm] = useState('');
    const [error, setError] = useState<string | null>(null);
    const searchEnabled = term.length >= 2;
    const search = useQuery({
        queryKey: ['profile', 'pinned-novel-search', term],
        queryFn: async () => (await novelService.searchNovels({ query: term, page_size: 20 })).results || [],
        enabled: searchEnabled,
    });
    const options: NovelCard[] = searchEnabled ? (search.data ?? []) : [];

    const onPinChanged = () => void invalidateProfileQueries(username);
    const pin = useUsersProfilePinnedCreate({ mutation: { onSuccess: onPinChanged } });
    const unpin = useUsersProfilePinnedDestroy({ mutation: { onSuccess: onPinChanged } });

    const handleAdd = async (novel: NovelCard | null) => {
        if (!novel) return;
        if (pinnedNovels.some((item) => item.id === novel.id)) return;
        setError(null);
        try {
            await pin.mutateAsync({ novelId: novel.id });
        } catch (err) {
            console.error('Error pinning novel:', err);
            setError(t('profile.pinError'));
        }
    };

    const handleRemove = async (novel: NovelCard) => {
        try {
            await unpin.mutateAsync({ novelId: novel.id });
        } catch (err) {
            console.error('Error unpinning novel:', err);
        }
    };

    return (
        <Box>
            <Typography variant="h6" gutterBottom>
                {t('profile.pinnedNovels')}
            </Typography>
            <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
                {t('profile.pinnedHint', { max: MAX_PINNED })}
            </Typography>
            {error && <Alert severity="error" sx={{ mb: 1 }}>{error}</Alert>}

            <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap', mb: 2 }}>
                {pinnedNovels.map((novel) => (
                    <Chip
                        key={novel.id}
                        avatar={
                            <Avatar
                                src={novel.suggested_source?.cover_min_url || undefined}
                                slotProps={{ img: { width: 200, height: 300, loading: 'lazy', decoding: 'async' } }}
                            >
                                <BookIcon fontSize="small" />
                            </Avatar>
                        }
                        label={getNovelDisplayTitle(novel)}
                        onDelete={() => void handleRemove(novel)}
                        deleteIcon={<CloseIcon />}
                    />
                ))}
            </Box>

            {pinnedNovels.length < MAX_PINNED && (
                <Autocomplete
                    options={options.filter((option) => !pinnedNovels.some((pinned) => pinned.id === option.id))}
                    getOptionLabel={(option) => getNovelDisplayTitle(option)}
                    loading={search.isFetching}
                    onChange={(_, value) => {
                        void handleAdd(value);
                    }}
                    onInputChange={(_, value) => setTerm(value)}
                    renderInput={(params) => (
                        <TextField
                            {...params}
                            label={t('profile.searchNovel')}
                            slotProps={{
                                ...params.slotProps,
                                input: {
                                    ...params.slotProps.input,
                                    endAdornment: (
                                        <>
                                            {search.isFetching ? <CircularProgress size={16} /> : null}
                                            {params.slotProps.input.endAdornment}
                                        </>
                                    ),
                                },
                            }}
                        />
                    )}
                />
            )}
        </Box>
    );
};

export default PinnedNovelsPicker;
