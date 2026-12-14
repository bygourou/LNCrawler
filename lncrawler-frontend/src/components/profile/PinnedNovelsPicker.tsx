import React, { useState } from 'react';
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
import { usersProfilePinnedCreate, usersProfilePinnedDestroy } from '../../generated/api/endpoints/users/users';
import type { NovelCard } from '../../generated/api/model';
import { getNovelDisplayTitle } from '@utils/Misc';

const MAX_PINNED = 6;

interface PinnedNovelsPickerProps {
    pinnedNovels: readonly NovelCard[];
    onChange: (novels: NovelCard[]) => void;
}

const PinnedNovelsPicker: React.FC<PinnedNovelsPickerProps> = ({ pinnedNovels, onChange }) => {
    const { t } = useTranslation();
    const [options, setOptions] = useState<NovelCard[]>([]);
    const [searching, setSearching] = useState(false);
    const [error, setError] = useState<string | null>(null);

    const search = async (query: string) => {
        if (query.length < 2) {
            setOptions([]);
            return;
        }
        setSearching(true);
        try {
            const data = await novelService.searchNovels({ query, page_size: 20 });
            setOptions(data.results || []);
        } catch (err) {
            console.error('Error searching novels:', err);
        } finally {
            setSearching(false);
        }
    };

    const handleAdd = async (novel: NovelCard | null) => {
        if (!novel) return;
        if (pinnedNovels.some((item) => item.id === novel.id)) return;
        setError(null);
        try {
            await usersProfilePinnedCreate(novel.id);
            onChange([...pinnedNovels, novel]);
        } catch (err) {
            console.error('Error pinning novel:', err);
            setError(t('profile.pinError'));
        }
    };

    const handleRemove = async (novel: NovelCard) => {
        try {
            await usersProfilePinnedDestroy(novel.id);
            onChange(pinnedNovels.filter((item) => item.id !== novel.id));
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
                            <Avatar src={novel.suggested_source?.cover_min_url || undefined}>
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
                    loading={searching}
                    onChange={(_, value) => {
                        void handleAdd(value);
                    }}
                    onInputChange={(_, value) => void search(value)}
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
                                            {searching ? <CircularProgress size={16} /> : null}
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
