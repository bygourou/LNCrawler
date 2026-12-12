import { Box, ButtonBase, Typography } from '@mui/material';
import ChevronRightIcon from '@mui/icons-material/ChevronRight';
import { useTranslation } from 'react-i18next';
import { SettingGroupHeading, SettingStepper, SettingSwitch } from '../SettingRows';
import DirectionalIcon from '../../DirectionalIcon';
import { useReaderSettings } from '../../hooks/useReaderSettings';
import { useSettingsContext } from '../settingsContext';

// The voice settings and the playback settings for reading aloud
const ListeningPage = () => {
  const { t } = useTranslation();
  const { ttsEngine, ttsHighlight } = useReaderSettings();
  const { onOpenPage } = useSettingsContext();
  const voiceSub = `${t(ttsEngine === 'neural' ? 'ttsSettings.qualityHd' : 'ttsSettings.qualityStandard')} · ${t(
    ttsHighlight === 'none' ? 'ttsSettings.highlightOff' : 'ttsSettings.highlightOn',
  )}`;

  return (
    <Box>
      <SettingGroupHeading>{t('ttsSettings.deviceVoice')}</SettingGroupHeading>
      <ButtonBase
        onClick={() => onOpenPage('voice')}
        sx={{ display: 'flex', width: '100%', alignItems: 'center', gap: 2, py: 1.5, textAlign: 'start', borderRadius: 1 }}
      >
        <Box sx={{ flex: 1, minWidth: 0 }}>
          <Typography sx={{ fontWeight: 600 }}>{t('readerSettingsPages.pages.voice')}</Typography>
          <Typography variant="body2" color="text.secondary" noWrap>{voiceSub}</Typography>
        </Box>
        <DirectionalIcon><ChevronRightIcon color="action" /></DirectionalIcon>
      </ButtonBase>
      <SettingStepper
        settingKey="ttsRate"
        settingId="ttsRate"
        title={t('ttsSettings.speed')}
        step={0.25}
        min={0.5}
        max={3}
        format={rate => `${rate.toFixed(2)}×`}
      />
      <SettingSwitch settingKey="ttsAutoNextChapter" settingId="ttsAutoNextChapter" title={t('ttsSettings.autoNextChapter')} />
      <SettingSwitch settingKey="ttsKeepScreenOn" settingId="ttsKeepScreenOn" title={t('ttsSettings.keepScreenOn')} sub={t('ttsSettings.keepScreenOnHint')} />
    </Box>
  );
};

export default ListeningPage;
