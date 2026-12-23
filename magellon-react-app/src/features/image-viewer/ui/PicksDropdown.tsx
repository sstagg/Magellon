import React, { useState } from 'react';
import { Box, ButtonBase, IconButton, Popover, Stack, Tooltip, Typography, alpha, useTheme } from '@mui/material';
import {
    Visibility as VisibleIcon,
    VisibilityOff as HiddenIcon,
    Lock as LockIcon,
    LockOpen as UnlockIcon,
    ExpandMore as ChevronIcon,
    DeleteOutlined as DeleteIcon,
} from '@mui/icons-material';

export interface PicksSet {
    oid: string;
    name: string;
    color: string;
    count: number;
    automatic: boolean;
    active: boolean;
    visible: boolean;
    locked: boolean;
}

interface PicksDropdownProps {
    sets: PicksSet[];
    /** Shown on the button while a preview is on screen (not a saved set). */
    previewLabel?: string | null;
    onOpenSet: (oid: string) => void;
    onToggleVisible: (oid: string) => void;
    onToggleLock: (oid: string) => void;
    /** Deletes a set (asks first). Omitted when the user can't edit. */
    onDeleteSet?: (oid: string) => void;
}

const meta = (s: PicksSet) =>
    `${s.automatic ? 'auto' : 'by hand'} · ${s.count} picks${s.automatic ? (s.locked ? ' · locked' : ' · editing') : ''}`;

/** Chooses which set of picks on this image to work on; each can also be
 *  shown faintly for comparison (eye) and, for auto picks, locked. */
export const PicksDropdown: React.FC<PicksDropdownProps> = ({
    sets, previewLabel, onOpenSet, onToggleVisible, onToggleLock, onDeleteSet,
}) => {
    const theme = useTheme();
    const [anchor, setAnchor] = useState<HTMLElement | null>(null);
    const active = sets.find((s) => s.active);
    const dot = (color: string, size = 12) => (
        <Box sx={{ width: size, height: size, borderRadius: '50%', border: `3px solid ${color}`, flexShrink: 0 }} />
    );

    return (
        <>
            <ButtonBase
                onClick={(e) => setAnchor(e.currentTarget)}
                aria-label="Choose picks"
                aria-haspopup="menu"
                sx={{
                    width: 300, minWidth: 180, flexShrink: 1, justifyContent: 'flex-start', gap: 1.25, px: 1.5, py: 0.75, borderRadius: 2,
                    border: `1px solid ${theme.palette.divider}`, backgroundColor: theme.palette.background.paper, textAlign: 'left',
                }}
            >
                {dot(previewLabel ? theme.palette.warning.main : active?.color ?? theme.palette.text.disabled)}
                <Box sx={{ flex: 1, minWidth: 0 }}>
                    <Typography variant="body2" noWrap sx={{ fontWeight: 600 }}>
                        {previewLabel ?? active?.name ?? 'No picks chosen'}
                    </Typography>
                    <Typography variant="caption" noWrap sx={{ color: 'text.secondary', display: 'block' }}>
                        {previewLabel ? 'preview · not saved' : active ? meta(active) : `${sets.length} set${sets.length === 1 ? '' : 's'} of picks on this image`}
                    </Typography>
                </Box>
                <ChevronIcon fontSize="small" />
            </ButtonBase>
            <Popover
                open={!!anchor}
                anchorEl={anchor}
                onClose={() => setAnchor(null)}
                anchorOrigin={{ vertical: 'bottom', horizontal: 'left' }}
                slotProps={{ paper: { sx: { width: 380, p: 1.25, mt: 0.5 } } }}
            >
                <Typography variant="overline" sx={{ color: 'text.secondary', lineHeight: 1.6 }}>Picks on this image</Typography>
                <Stack spacing={0.75} role="menu">
                    {sets.length === 0 && (
                        <Typography variant="body2" sx={{ color: 'text.secondary', py: 1 }}>
                            None yet. Use Create new to pick by hand, or Auto-pick.
                        </Typography>
                    )}
                    {sets.map((s) => (
                        <Box
                            key={s.oid}
                            data-set={s.name}
                            sx={{
                                display: 'flex', alignItems: 'center', gap: 0.5, p: 0.25, borderRadius: 1.5,
                                border: `1px solid ${s.active ? theme.palette.primary.main : theme.palette.divider}`,
                                backgroundColor: s.active ? alpha(theme.palette.primary.main, 0.12) : 'transparent',
                            }}
                        >
                            <Tooltip title={s.active ? 'The open set is always shown' : s.visible ? 'Hide from the image' : 'Show faintly on the image to compare'}>
                                <span>
                                    <IconButton size="small" disabled={s.active} onClick={() => onToggleVisible(s.oid)}
                                        aria-label={`${s.visible ? 'Hide' : 'Show'} ${s.name}`}>
                                        {s.visible || s.active ? <VisibleIcon fontSize="small" /> : <HiddenIcon fontSize="small" />}
                                    </IconButton>
                                </span>
                            </Tooltip>
                            <ButtonBase
                                role="menuitem"
                                onClick={() => { onOpenSet(s.oid); setAnchor(null); }}
                                aria-label={`Open ${s.name}`}
                                sx={{ flex: 1, minWidth: 0, justifyContent: 'flex-start', gap: 1, py: 0.5, textAlign: 'left' }}
                            >
                                {dot(s.color, 10)}
                                <Box sx={{ minWidth: 0 }}>
                                    <Typography variant="body2" noWrap sx={{ fontWeight: 600 }} title={s.name}>{s.name}</Typography>
                                    <Typography variant="caption" sx={{ color: 'text.secondary' }}>{meta(s)}</Typography>
                                </Box>
                            </ButtonBase>
                            {s.automatic && (
                                <Tooltip title={s.locked ? 'Locked: click to allow editing' : 'Click to lock'}>
                                    <IconButton size="small" onClick={() => onToggleLock(s.oid)} aria-label={`${s.locked ? 'Unlock' : 'Lock'} ${s.name}`}>
                                        {s.locked ? <LockIcon fontSize="small" color="warning" /> : <UnlockIcon fontSize="small" />}
                                    </IconButton>
                                </Tooltip>
                            )}
                            {onDeleteSet && (
                                <Tooltip title="Delete this set of picks">
                                    <IconButton size="small" onClick={() => onDeleteSet(s.oid)} aria-label={`Delete ${s.name}`}>
                                        <DeleteIcon fontSize="small" />
                                    </IconButton>
                                </Tooltip>
                            )}
                        </Box>
                    ))}
                </Stack>
                <Typography variant="caption" sx={{ color: 'text.secondary', display: 'block', mt: 1 }}>
                    Eye: show a set faintly to compare. Lock: auto picks are locked until you click Edit.
                </Typography>
            </Popover>
        </>
    );
};
