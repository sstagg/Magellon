import React, { useState } from 'react';
import type {
    SelectChangeEvent} from '@mui/material';
import {
    Box,
    Paper,
    IconButton,
    ToggleButton,
    ToggleButtonGroup,
    Chip,
    Divider,
    FormControl,
    Select,
    MenuItem,
    Tooltip,
    useMediaQuery,
    CircularProgress,
    Menu,
    Slider,
} from '@mui/material';
import {
    Add as AddIcon,
    Remove as RemoveIcon,
    Delete as DeleteIcon,
    Save as SaveIcon,
    Undo as UndoIcon,
    Redo as RedoIcon,
    ZoomIn as ZoomInIcon,
    ZoomOut as ZoomOutIcon,
    CenterFocusStrong as CenterFocusStrongIcon,
        AutoFixHigh as AutoFixHighIcon,
    Settings as SettingsIcon,
    Help as HelpIcon,
    Refresh as RefreshIcon,
    Download as DownloadIcon,
    SelectAll as SelectAllIcon,
    Brush as BrushIcon,
    CropFree as CropFreeIcon,
    PanTool as PanToolIcon,
    TouchApp as TouchAppIcon,
    MoreVert,
    RadioButtonUnchecked as RadiusIcon,
} from '@mui/icons-material';
import { Move, Ruler } from 'lucide-react';
import type { Tool } from '../lib/useParticleOperations.ts';

const TOOL_LABELS: Record<Tool, string> = {
    add:    'Add  [1]',
    remove: 'Remove  [2]',
    select: 'Select  [3]',
    move:   'Move  [4]',
    box:    'Box  [5]',
    brush:  'Brush  [6]',
    lasso:  'Lasso  [L]',
    sam2:   'SAM2  [S]',
    auto:   'Auto',
    pan:    'Pan',
    ruler:  'Ruler  [R]',
};
import type { ParticlePickingDto } from '../../../entities/particle-picking/types.ts';

export interface ParticleToolbarProps {
    selectedParticlePicking: ParticlePickingDto | null;
    ImageParticlePickings: ParticlePickingDto[] | null;
    isIPPLoading: boolean;
    OnIppSelected: (event: SelectChangeEvent) => void;
    onRefresh: () => void;
    onCreateNew: () => void;
    onSave: () => void;
    onExportCoco: () => void;
    tool: Tool;
    onToolChange: (tool: Tool) => void;
    onUndo: () => void;
    onRedo: () => void;
    canUndo: boolean;
    canRedo: boolean;
    onSelectAll: () => void;
    onCopy: () => void;
    onPaste: () => void;
    onDelete: () => void;
    hasSelection: boolean;
    hasCopied: boolean;
    zoom: number;
    onZoomIn: () => void;
    onZoomOut: () => void;
    onZoomReset: () => void;
    showGrid: boolean;
    onToggleGrid: () => void;
    onAutoPickRun: () => void;
    isAutoPickingRunning: boolean;
    particleRadius: number;
    particleRadiusMax: number;
    onParticleRadiusChange: (radius: number) => void;
    onSettingsOpen: () => void;
    onHelpOpen: () => void;
    isMobile: boolean;
    isFullscreen: boolean;
    onToggleFullscreen: () => void;
    /** View-only session: show saved picks, hide every action that changes them. */
    readOnly?: boolean;
    /** The picks dropdown above chooses the record instead (wide screens). */
    hideRecordSelect?: boolean;
    /** Class control (for new picks / mark selected), shown after the tools. */
    classControl?: React.ReactNode;
    /** Ångström per pixel, to show the circle size as a diameter in Å. */
    pixelSize?: number;
}

export const ParticleToolbar: React.FC<ParticleToolbarProps> = ({
    selectedParticlePicking,
    ImageParticlePickings,
    isIPPLoading,
    OnIppSelected,
    onRefresh,
    onCreateNew,
    onSave,
    onExportCoco,
    tool,
    onToolChange,
    onUndo,
    onRedo,
    canUndo,
    canRedo,
    onSelectAll,
    onCopy,
    onPaste,
    onDelete,
    hasSelection,
    hasCopied,
    zoom,
    onZoomIn,
    onZoomOut,
    onZoomReset,
    showGrid,
    onToggleGrid,
    onAutoPickRun,
    isAutoPickingRunning,
    particleRadius,
    particleRadiusMax,
    onParticleRadiusChange,
    onSettingsOpen,
    onHelpOpen,
    readOnly = false,
    hideRecordSelect = false,
    classControl,
    pixelSize,
}) => {
    // Tool names next to the icons only when there is room; tooltips always.
    const wide = useMediaQuery("(min-width:1500px)");
    const [actionsAnchor, setActionsAnchor] = useState<null | HTMLElement>(null);
    const [pickingRecordMenuOpen, setPickingRecordMenuOpen] = useState(false);

    return (
        <Paper elevation={1} sx={{ px: 1, py: 0.5 }}>
            <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5, flexWrap: 'wrap' }}>

                {/* Picking-record dropdown — each entry is one saved set of
                    particle picks (manual or auto) for this image. */}
                {!hideRecordSelect && (
                <Tooltip title={pickingRecordMenuOpen ? '' : "Particle-picking records for this image (manual or auto)"}>
                    <FormControl size="small" sx={{ minWidth: 160, maxWidth: 220 }}>
                        <Select
                            displayEmpty
                            value={selectedParticlePicking?.oid || ""}
                            onChange={OnIppSelected}
                            onOpen={() => setPickingRecordMenuOpen(true)}
                            onClose={() => setPickingRecordMenuOpen(false)}
                            sx={{
                                height: 28, fontSize: '0.75rem',
                                '& .MuiSelect-select': { py: 0.25 },
                            }}
                            startAdornment={isIPPLoading ? <CircularProgress size={14} sx={{ mr: 0.5 }} /> : null}
                        >
                            <MenuItem value=""><em>Picking record…</em></MenuItem>
                            {Array.isArray(ImageParticlePickings) && ImageParticlePickings?.map((ipp) => (
                                <MenuItem key={ipp.oid} value={ipp.oid} sx={{ fontSize: '0.8rem' }}>
                                    {ipp.name}
                                </MenuItem>
                            ))}
                        </Select>
                    </FormControl>
                </Tooltip>
                )}

                {/* Picking-record actions dropdown */}
                <Tooltip title="Picking record actions">
                    <IconButton size="small" onClick={(e) => setActionsAnchor(e.currentTarget)} sx={{ p: 0.25 }}>
                        <MoreVert sx={{ fontSize: 18 }} />
                    </IconButton>
                </Tooltip>
                <Menu
                    anchorEl={actionsAnchor}
                    open={Boolean(actionsAnchor)}
                    onClose={() => setActionsAnchor(null)}
                    slotProps={{ paper: { sx: { minWidth: 180 } } }}
                >
                    <MenuItem onClick={() => { onRefresh(); setActionsAnchor(null); }}>
                        <RefreshIcon sx={{ fontSize: 18, mr: 1 }} /> Refresh
                    </MenuItem>
                    {!readOnly && (
                        <MenuItem onClick={() => { onCreateNew(); setActionsAnchor(null); }}>
                            <AddIcon sx={{ fontSize: 18, mr: 1 }} /> New picking record
                        </MenuItem>
                    )}
                    {!readOnly && (
                        <MenuItem onClick={() => { onSave(); setActionsAnchor(null); }} disabled={!selectedParticlePicking}>
                            <SaveIcon sx={{ fontSize: 18, mr: 1 }} /> Save
                        </MenuItem>
                    )}
                    {!readOnly && <MenuItem onClick={() => { onSelectAll(); setActionsAnchor(null); }}><SelectAllIcon sx={{ fontSize: 18, mr: 1 }} /> Select all picks</MenuItem>}
                    {!readOnly && <MenuItem onClick={() => { onDelete(); setActionsAnchor(null); }} disabled={!hasSelection}><DeleteIcon sx={{ fontSize: 18, mr: 1 }} /> Delete selected</MenuItem>}
                    <MenuItem onClick={() => { onExportCoco(); setActionsAnchor(null); }} disabled={!selectedParticlePicking}>
                        <DownloadIcon sx={{ fontSize: 18, mr: 1 }} /> Export as COCO
                    </MenuItem>
                </Menu>

                <Divider orientation="vertical" flexItem sx={{ mx: 0.25 }} />

                {readOnly && (
                    <Tooltip title="You can view the saved picks in this session but not change them">
                        <Chip label="View only" size="small" variant="outlined" sx={{ height: 22, fontSize: '0.7rem' }} />
                    </Tooltip>
                )}

                {/* Tool toggles */}
                {!readOnly && <>
                <ToggleButtonGroup
                    value={tool}
                    exclusive
                    onChange={(_, v) => v && onToolChange(v)}
                    size="small"
                    sx={{ height: 28, '& .MuiToggleButton-root': { px: 0.75 } }}
                >
                    {([
                        ['add', 'Add', <AddIcon key="i" sx={{ fontSize: 16 }} />, 'Click a particle to add a pick (1)'],
                        ['remove', 'Remove', <RemoveIcon key="i" sx={{ fontSize: 16 }} />, 'Click a pick to delete it (2)'],
                        ['move', 'Move', <Move key="i" size={14} />, 'Drag a pick to a new place (4)'],
                        ['select', 'Select', <TouchAppIcon key="i" sx={{ fontSize: 16 }} />, 'Click picks to select them (3)'],
                        ['box', 'Box', <CropFreeIcon key="i" sx={{ fontSize: 16 }} />, 'Drag a rectangle to select picks (5)'],
                        ['ruler', 'Ruler', <Ruler key="i" size={14} />, 'Drag across a particle to measure it in Å (R)'],
                        ['pan', 'Pan', <PanToolIcon key="i" sx={{ fontSize: 16 }} />, 'Drag to move around the image'],
                    ] as [Tool, string, React.ReactNode, string][]).map(([value, label, icon, tip]) => (
                        <ToggleButton key={value} value={value} aria-label={label} sx={{ gap: 0.5, textTransform: 'none', fontSize: '0.72rem' }}>
                            <Tooltip title={wide ? tip : `${label}: ${tip}`}><Box component="span" sx={{ display: 'inline-flex', alignItems: 'center', gap: 0.5 }}>{icon}{wide && label}</Box></Tooltip>
                        </ToggleButton>
                    ))}
                </ToggleButtonGroup>

                {classControl && <>
                    <Divider orientation="vertical" flexItem sx={{ mx: 0.25 }} />
                    {classControl}
                </>}
                </>}

                <Divider orientation="vertical" flexItem sx={{ mx: 0.25 }} />

                <Tooltip title="Circle size: the particle diameter">
                    <Box sx={{
                        display: 'flex',
                        alignItems: 'center',
                        gap: 0.75,
                        width: 152,
                        height: 28,
                        px: 0.5,
                    }}>
                        <RadiusIcon sx={{ fontSize: 16, color: 'text.secondary', flexShrink: 0 }} />
                        <Slider
                            size="small"
                            min={4}
                            max={Math.max(4, particleRadiusMax)}
                            step={1}
                            value={Math.max(4, Math.min(particleRadius, particleRadiusMax))}
                            onChange={(_, value) => onParticleRadiusChange(Array.isArray(value) ? value[0] : value)}
                            sx={{ flex: 1, minWidth: 72 }}
                        />
                        <Chip
                            label={pixelSize ? `${Math.round(2 * particleRadius * pixelSize)} Å` : `${Math.round(particleRadius)} px`}
                            size="small"
                            variant="outlined"
                            sx={{ height: 20, minWidth: 38, fontSize: '0.62rem' }}
                        />
                    </Box>
                </Tooltip>

                <Divider orientation="vertical" flexItem sx={{ mx: 0.25 }} />

                {!readOnly && <>
                {/* Undo / Redo */}
                <Tooltip title="Undo"><span><IconButton size="small" onClick={onUndo} disabled={!canUndo} sx={{ p: 0.25 }}><UndoIcon sx={{ fontSize: 16 }} /></IconButton></span></Tooltip>
                <Tooltip title="Redo"><span><IconButton size="small" onClick={onRedo} disabled={!canRedo} sx={{ p: 0.25 }}><RedoIcon sx={{ fontSize: 16 }} /></IconButton></span></Tooltip>

                <Divider orientation="vertical" flexItem sx={{ mx: 0.25 }} />

                </>}

                {/* Zoom */}
                <Tooltip title="Zoom In"><IconButton size="small" onClick={onZoomIn} sx={{ p: 0.25 }}><ZoomInIcon sx={{ fontSize: 16 }} /></IconButton></Tooltip>
                <Tooltip title="Zoom Out"><IconButton size="small" onClick={onZoomOut} sx={{ p: 0.25 }}><ZoomOutIcon sx={{ fontSize: 16 }} /></IconButton></Tooltip>
                <Tooltip title="Reset"><IconButton size="small" onClick={onZoomReset} sx={{ p: 0.25 }}><CenterFocusStrongIcon sx={{ fontSize: 16 }} /></IconButton></Tooltip>

                <Box sx={{ flex: 1 }} />

                {/* Right side */}
                {!readOnly && !hideRecordSelect && <>
                <Tooltip title="Auto-pick"><IconButton size="small" onClick={onAutoPickRun} disabled={isAutoPickingRunning} color="primary" sx={{ p: 0.25 }}><AutoFixHighIcon sx={{ fontSize: 16 }} /></IconButton></Tooltip>
                <Tooltip title="Settings"><IconButton size="small" onClick={onSettingsOpen} sx={{ p: 0.25 }}><SettingsIcon sx={{ fontSize: 16 }} /></IconButton></Tooltip>
                </>}
                <Tooltip title="Help (H)"><IconButton size="small" onClick={onHelpOpen} sx={{ p: 0.25 }}><HelpIcon sx={{ fontSize: 16 }} /></IconButton></Tooltip>
            </Box>
        </Paper>
    );
};
