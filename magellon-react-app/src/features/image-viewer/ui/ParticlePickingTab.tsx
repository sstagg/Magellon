import React, { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import type {
    SelectChangeEvent} from '@mui/material';
import {
    Box,
    Paper,
    Stack,
    Alert,
    Button,
    MenuItem,
    Select,
    Typography,
    Snackbar,
    SpeedDial,
    SpeedDialAction,
    SpeedDialIcon,
    LinearProgress,
    useTheme,
    useMediaQuery,
    Tooltip,
    IconButton,
    Chip,
    Dialog,
    DialogTitle,
    DialogContent,
    DialogActions,
} from '@mui/material';
import {
    Save as SaveIcon,
    Download as DownloadIcon,
    Upload as UploadIcon,
    AutoFixHigh as AutoFixHighIcon,
    Close as CloseIcon,
    CheckCircle as CheckCircleIcon,
    Help as HelpIcon,
    ViewSidebarOutlined as PanelOpenIcon,
    LastPage as PanelCloseIcon,
    Lock as LockIcon,
} from '@mui/icons-material';
import { Circle } from 'lucide-react';
import { ParticleSessionDialog } from './ParticleSessionDialog.tsx';
import type ImageInfoDto from '../../../entities/image/types.ts';
import type { ParticlePickingDto } from '../../../entities/particle-picking/types.ts';
import { useImageViewerStore } from '../model/imageViewerStore.ts';
import { settings } from '../../../shared/config/settings.ts';
import type { Point, ParticleClass, Tool } from '../lib/useParticleOperations.ts';
import { useParticleOperations } from '../lib/useParticleOperations.ts';
import { ParticleCanvas } from './ParticleCanvas.tsx';
import { ParticleToolbar } from './ParticleToolbar.tsx';
import { ParticleSettingsPanel } from './ParticleSettingsDrawer.tsx';
import { ParticleHelpDialog } from './ParticleHelpDialog.tsx';
import { BatchRunDialog } from './BatchRunDialog.tsx';
import { PicksDropdown } from './PicksDropdown.tsx';
import type { PicksSet } from './PicksDropdown.tsx';
import { PickStatistics, useSessionRuns } from './PickStatistics.tsx';
import type { ImageSetRow } from './PickStatistics.tsx';
import { isAutomaticRecord, layerColor, recordPoints, useLayerPrefs } from '../model/pickLayers.ts';
import { createParticlePickingEntity, deleteParticlePicking } from '../../particle-picking/api/ParticlePickingRestService.ts';
import { useSidePanelStore } from '../../../shared/lib/stores/useBottomPanelStore.ts';
import { useSettingsPanelSlot } from '../../../shared/lib/stores/useSettingsPanelSlot.ts';
import { apiErrorMessage } from '../../../shared/api/apiError.ts';
import { useSessionAccess } from '../api/useSessionAccess.ts';

const BASE_URL = settings.ConfigData.SERVER_WEB_API_URL;

interface ParticlePickingTabProps {
    selectedImage: ImageInfoDto | null;
    ImageParticlePickings: ParticlePickingDto[] | null;
    isIPPLoading: boolean;
    isIPPError: boolean;
    onParticlePickingLoad: () => void;
    OnIppSelected: (event: SelectChangeEvent) => void;
    /** Saves the selected record; resolves to whether it worked. */
    handleSave: () => Promise<boolean> | void;
    handleOpen: () => void;
    handleClose: () => void;
    handleIppUpdate: (ipp: ParticlePickingDto) => void;
}

/** Picks that belong to a preview (or its retune / session training), not yet kept. */
const isPreviewPick = (p: Point) =>
    !!p.id && (p.id.startsWith('preview-') || p.id.startsWith('retune-') || p.id.startsWith('trained-'));

export const ParticlePickingTab: React.FC<ParticlePickingTabProps> = ({
    selectedImage,
    ImageParticlePickings,
    isIPPLoading,
    isIPPError: _isIPPError,
    onParticlePickingLoad,
    OnIppSelected,
    handleSave,
    handleOpen,
    handleClose,
    handleIppUpdate
}) => {
    const theme = useTheme();
    const isMobile = useMediaQuery(theme.breakpoints.down('sm'));

    const {
        selectedParticlePicking,
        setSelectedParticlePicking,
        isParticlePickingDialogOpen,
        currentSession
    } = useImageViewerStore();

    const sessionName = currentSession?.name || '';
    // Viewers, and Members on someone else's session, may look at saved
    // picks but not run, add, edit or save them (the backend refuses those).
    const sessionAccess = useSessionAccess(sessionName);
    const readOnly = !sessionAccess.canWrite;
    // Layers: show/hide and lock per picking record (a browser setting).
    const layerPrefs = useLayerPrefs();
    const activeLocked = !readOnly && layerPrefs.isLocked(selectedParticlePicking);
    // Editing is off for viewers, and on a locked layer.
    const editLocked = readOnly || activeLocked;
    // Side panel: Settings (auto-pick only) | Statistics.
    const [panelTab, setPanelTab] = useState<'settings' | 'statistics'>('statistics');
    // Auto-pick was started: Settings is usable even while a set picked by hand is open.
    const [autoPickMode, setAutoPickMode] = useState(false);
    // Save / Discard pressed in the banner, passed on to the settings panel.
    const [previewAction, setPreviewAction] = useState<{ kind: 'accept' | 'discard'; nonce: number } | null>(null);
    // Bumped after every save, so the statistics reload.
    const [statsKey, setStatsKey] = useState(0);
    const pixelSize = (selectedImage as { pixelSize?: number } | null)?.pixelSize;
    const validPixelSize = typeof pixelSize === 'number' && pixelSize > 0 ? pixelSize : undefined;
    const sessionRuns = useSessionRuns(sessionName, statsKey);

    // UI-only state (display controls, not sent to backend)
    const [tool, setTool] = useState<Tool>('add');
    const [showGrid, setShowGrid] = useState(false);
    const [zoom, setZoom] = useState(1);
    const [isFullscreen, setIsFullscreen] = useState(false);
    const [helpOpen, setHelpOpen] = useState(false);
    const [batchDialogOpen, setBatchDialogOpen] = useState(false);
    const [batchBackend, setBatchBackend] = useState<string>('');
    const [activeClass, setActiveClass] = useState('1');
    const [customParticleRadius, setCustomParticleRadius] = useState<number | null>(null);

    const PARTICLE_OPACITY = 0.8;
    const SHOW_CROSSHAIR = true;

    // Settings panel — opens in the app-level SidePanelArea (same as Jobs/Logs)
    const { activePanel, togglePanel } = useSidePanelStore();
    const settingsOpen = activePanel === 'settings';
    // Subscribe to ONLY the (stable) store setters — never the `content`
    // value. Selecting the whole store made this tab re-render every time
    // it pushed content, a self-feedback edge that can amplify into a
    // render loop when combined with churning effect deps.
    const setContent = useSettingsPanelSlot((s) => s.setContent);
    const clearContent = useSettingsPanelSlot((s) => s.clearContent);

    // Algorithm parameters — single dict driven by schema. Defaults tuned so a
    // default "Run" completes in seconds, not minutes, on a typical micrograph.
    // template_paths is intentionally absent here — it gets populated from the
    // plugin schema defaults when the settings drawer opens, so the schema-declared
    // paths (/gpfs/templates/...) are used rather than an empty list.
    const [pickerParams, setPickerParams] = useState<Record<string, unknown>>({
        image_pixel_size: 1.0,
        template_pixel_size: 2.646,
        diameter_angstrom: 220.0,
        threshold: 0.35,
        max_peaks: 500,
        bin_factor: 4,
        invert_templates: true,
        lowpass_resolution: 12.0,
    });

    // Auto-fill image_pixel_size from the selected image's metadata when known.
    useEffect(() => {
        const apix = (selectedImage as { pixelSize?: number })?.pixelSize;
        if (typeof apix === 'number' && apix > 0) {
            setPickerParams((prev) =>
                prev.image_pixel_size && prev.image_pixel_size !== 1.0
                    ? prev
                    : { ...prev, image_pixel_size: apix },
            );
        }
    }, [selectedImage?.oid]); // eslint-disable-line react-hooks/exhaustive-deps

    // Preview state — particles shown on canvas before committing
    const [previewParticles, setPreviewParticles] = useState<Point[] | null>(null);
    // A preview's score map and settings live in the Settings tab: show it.
    const hasPreview = !!previewParticles;
    useEffect(() => { if (hasPreview) setPanelTab('settings'); }, [hasPreview]);
    const [lastResultCount, setLastResultCount] = useState<number | null>(null);

    const [snackbar, setSnackbar] = useState<{ open: boolean; message: string; severity: 'success' | 'error' | 'info' | 'warning' }>({
        open: false,
        message: '',
        severity: 'info'
    });

    const showSnackbar = (message: string, severity: 'success' | 'error' | 'info' | 'warning' = 'info') => {
        setSnackbar({ open: true, message, severity });
    };

    // Particle classes
    const [particleClasses, setParticleClasses] = useState<ParticleClass[]>([
        { id: '1', name: 'Good', color: '#00e676', count: 0, visible: true, icon: <CheckCircleIcon fontSize="small" /> },
        { id: '2', name: 'Edge', color: '#ff9800', count: 0, visible: true, icon: <Circle size={16} /> },
        { id: '3', name: 'Contamination', color: '#f44336', count: 0, visible: true, icon: <CloseIcon fontSize="small" /> },
        { id: '4', name: 'Uncertain', color: '#9c27b0', count: 0, visible: true, icon: <HelpIcon fontSize="small" /> }
    ]);

    // Particle operations hook
    const {
        particles,
        selectedParticles,
        setSelectedParticles,
        history,
        historyIndex,
        copiedParticles,
        stats,
        isAutoPickingRunning,
        autoPickingProgress,
        imageShape,
        circleSizes,
        setImageShape,
        setNaturalShape,
        scaleUnknown,
        undo,
        redo,
        selectAll,
        deselectAll,
        deleteSelected,
        copySelected,
        pasteParticles,
        handleParticlesUpdate,
        exportParticles,
        importParticles,
        runAutoPicking,
        dispatchPick,
        sam2Click,
        isSam2Loading,
        sam2MaskPolygon,
    } = useParticleOperations({
        selectedParticlePicking,
        handleIppUpdate,
        selectedImage,
        sessionName,
        particleClasses,
        setParticleClasses,
        pickerParams,
        showSnackbar,
        onIppSaved: () => {
            // Refresh IPP list so the newly-saved record appears in the dropdown.
            onParticlePickingLoad();
        },
        onRefreshIppList: onParticlePickingLoad,
        savedPickings: ImageParticlePickings,
    });

    // Circle sizes for drawing picks come from the backend with the image size.
    const DEFAULT_PARTICLE_RADIUS = circleSizes?.defaultRadius ?? 15;
    const PARTICLE_RADIUS = customParticleRadius ?? DEFAULT_PARTICLE_RADIUS;
    const PARTICLE_RADIUS_MAX = circleSizes?.maxRadius ?? 256;

    // --- Layers: the image's picking records ---
    const records = useMemo(
        () => (Array.isArray(ImageParticlePickings) ? ImageParticlePickings : []),
        [ImageParticlePickings]);
    const activeOid = selectedParticlePicking?.oid ?? null;
    // A selection only belongs to Select / Box: switching to another tool
    // clears it, so the class control goes back to "Class for new picks".
    useEffect(() => {
        if (tool !== 'select' && tool !== 'box') setSelectedParticles(new Set());
    }, [tool]); // eslint-disable-line react-hooks/exhaustive-deps

    const layers: PicksSet[] = records.map((record, index) => ({
        oid: record.oid,
        name: record.name ?? 'untitled',
        color: layerColor(index),
        // The set being edited counts live; the others as the backend counted them.
        count: record.oid === activeOid ? particles.length : (record.total ?? 0),
        automatic: isAutomaticRecord(record),
        active: record.oid === activeOid,
        visible: layerPrefs.isVisible(record.oid, activeOid),
        locked: layerPrefs.isLocked(record),
    }));
    // Counts per set come from the backend; only the set being edited is
    // counted here, live, since its picks exist only in the browser until saved.
    const imageRows: ImageSetRow[] = records.map((record) => {
        const row = { oid: record.oid, name: record.name ?? 'untitled', active: record.oid === activeOid };
        if (record.oid !== activeOid) return { ...row, total: record.total ?? 0, classes: record.classes ?? null };
        const points = previewParticles ? particles.filter((p) => !isPreviewPick(p)) : particles;
        const classes: Record<string, number> = {};
        for (const p of points) { const c = String(p.class ?? '1'); classes[c] = (classes[c] ?? 0) + 1; }
        const sorted = !isAutomaticRecord(record) || points.some((p) => p.type === 'manual');
        return { ...row, total: points.length, classes: sorted ? classes : null };
    });
    const activeAutomatic = !!selectedParticlePicking && isAutomaticRecord(selectedParticlePicking);
    // Settings only matter for auto-pick: off for a set picked by hand.
    const settingsEnabled = !readOnly && (autoPickMode || !!previewParticles || !selectedParticlePicking || activeAutomatic);
    const sessionTotal = sessionRuns.runs?.find((r) => r.name === selectedParticlePicking?.name)?.particle_count;

    const overlays = layers
        .filter((l) => l.visible && !l.active)
        .map((l) => ({
            oid: l.oid,
            color: l.color,
            points: recordPoints(records.find((r) => r.oid === l.oid)),
        }));

    // --- Saving automatically ---
    // Picks save a moment after each change, on an unlocked layer, except
    // while a preview is on screen (a preview is only kept by Accept).
    const [saveState, setSaveState] = useState<'saved' | 'unsaved' | 'saving' | 'error'>('saved');
    const autosaveTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
    useEffect(() => {
        if (autosaveTimer.current) clearTimeout(autosaveTimer.current);
        if (!selectedParticlePicking || editLocked || previewParticles) return;
        const saved = records.find((r) => r.oid === selectedParticlePicking.oid);
        const savedSignature = JSON.stringify(recordPoints(saved).map((p) => [Math.round(p.x), Math.round(p.y), p.class ?? '1']));
        const currentSignature = JSON.stringify(particles.map((p) => [Math.round(p.x), Math.round(p.y), p.class ?? '1']));
        if (!saved || savedSignature === currentSignature) {
            setSaveState((prev) => (prev === 'saving' ? prev : 'saved'));
            return;
        }
        setSaveState('unsaved');
        autosaveTimer.current = setTimeout(async () => {
            setSaveState('saving');
            const ok = await handleSave();
            setSaveState(ok === false ? 'error' : 'saved');
            if (ok !== false) setStatsKey((k) => k + 1);
        }, 1200);
        return () => {
            if (autosaveTimer.current) clearTimeout(autosaveTimer.current);
        };
    }, [particles, selectedParticlePicking?.oid, editLocked, previewParticles, records]); // eslint-disable-line react-hooks/exhaustive-deps

    const activateLayer = useCallback((oid: string) => {
        const record = records.find((r) => r.oid === oid);
        if (record) {
            setSelectedParticlePicking(record);
            setAutoPickMode(false);
            setPanelTab(isAutomaticRecord(record) ? 'settings' : 'statistics');
        }
    }, [records, setSelectedParticlePicking]);

    const toggleLock = useCallback((oid: string) => {
        const record = records.find((r) => r.oid === oid);
        if (!record) return;
        const locked = layerPrefs.isLocked(record);
        layerPrefs.setLocked(oid, !locked);
        showSnackbar(locked ? `“${record.name}” unlocked: changes save automatically` : `“${record.name}” locked`, 'info');
    }, [records, layerPrefs]); // eslint-disable-line react-hooks/exhaustive-deps

    // Delete a set of picks (asks first).
    const [deleteTarget, setDeleteTarget] = useState<ParticlePickingDto | null>(null);
    const [deleting, setDeleting] = useState(false);
    const confirmDelete = useCallback(async () => {
        if (!deleteTarget) return;
        setDeleting(true);
        try {
            if (deleteTarget.oid === selectedParticlePicking?.oid) {
                if (autosaveTimer.current) clearTimeout(autosaveTimer.current);
                setSelectedParticlePicking(null);
            }
            await deleteParticlePicking(deleteTarget.oid);
            showSnackbar(`Deleted “${deleteTarget.name}”`, 'success');
            setDeleteTarget(null);
            await onParticlePickingLoad();
            setStatsKey((k) => k + 1);
        } catch (err) {
            showSnackbar(`Could not delete: ${apiErrorMessage(err, 'unknown error')}`, 'error');
        } finally {
            setDeleting(false);
        }
    }, [deleteTarget, selectedParticlePicking?.oid, setSelectedParticlePicking, onParticlePickingLoad]); // eslint-disable-line react-hooks/exhaustive-deps

    /** Save a preview as a new set of picks, named after the picker and the
     *  time (e.g. “Topaz · 24 Nov 14:05”), locked against accidental edits. */
    const keepPreview = useCallback(async (backend?: string): Promise<string | null> => {
        if (!selectedImage?.oid) return null;
        const b = (backend || '').toLowerCase();
        const picker = b.includes('topaz') ? 'Topaz' : b.includes('template') ? 'Template Picker' : backend ? backend : 'Auto-pick';
        const stamp = new Date().toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }).replace(',', '');
        let name = `${picker} · ${stamp}`;
        const taken = new Set(records.map((r) => (r.name ?? '').toLowerCase()));
        for (let i = 2; taken.has(name.toLowerCase()); i++) name = `${picker} · ${stamp} (${i})`;
        try {
            const created = await createParticlePickingEntity(name, selectedImage.oid, selectedImage.name);
            // Saved picks get ordinary ids, so they're no longer treated as a preview.
            const keep = particles.filter(isPreviewPick).map((p) => ({ ...p, id: String(p.id).replace(/^(preview|retune|trained)-/, 'auto-') }));
            setSelectedParticlePicking({ ...created, data_json: keep, temp: JSON.stringify(keep), image_shape: imageShape } as ParticlePickingDto);
            layerPrefs.setLocked(created.oid, true);
            const ok = await handleSave();
            await onParticlePickingLoad();
            setStatsKey((k) => k + 1);
            setAutoPickMode(false);
            return ok === false ? null : name;
        } catch {
            return null;
        }
    }, [records, selectedImage?.oid, particles, imageShape, layerPrefs, handleSave, onParticlePickingLoad, setSelectedParticlePicking]);

    useEffect(() => {
        setCustomParticleRadius(null);
    }, [selectedImage?.oid]);

    const handleParticleRadiusChange = useCallback((radius: number) => {
        const nextRadius = Math.max(4, Math.min(Math.round(radius), PARTICLE_RADIUS_MAX));
        setCustomParticleRadius(nextRadius);
        if (selectedParticles.size === 0) return;
        const updated = particles.map((p) =>
            selectedParticles.has(p.id || '') ? { ...p, radius: nextRadius } : p
        );
        handleParticlesUpdate(updated);
    }, [PARTICLE_RADIUS_MAX, selectedParticles, particles, handleParticlesUpdate]);

    // Global keyboard shortcuts — declared here so undo/redo/etc. are in scope
    const handleKeyDown = useCallback((e: KeyboardEvent) => {
        const tag = (e.target as HTMLElement)?.tagName?.toLowerCase();
        if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
        if (editLocked) return;  // every shortcut here edits picks or switches editing tools

        const ctrl = e.ctrlKey || e.metaKey;

        if (!ctrl && !e.shiftKey) {
            switch (e.key) {
                case '1': setTool('add'); break;
                case '2': setTool('remove'); break;
                case '3': setTool('select'); break;
                case '4': setTool('move'); break;
                case '5': setTool('box'); break;
                case '6': setTool('brush'); break;
                case 's': case 'S': setTool('sam2'); break;
                case 'r': case 'R': setTool('ruler'); break;
                case 'h': case 'H': setHelpOpen(true); break;
                case '+': case '=': setZoom((z) => Math.min(z * 1.2, 5)); break;
                case '-': setZoom((z) => Math.max(z / 1.2, 0.2)); break;
                case '0': setZoom(1); break;
                case 'Delete': case 'Backspace': deleteSelected(); break;
            }
        } else if (ctrl && !e.shiftKey) {
            switch (e.key.toLowerCase()) {
                case 'z': undo(); e.preventDefault(); break;
                case 'a': selectAll(); e.preventDefault(); break;
                case 's': handleSave(); e.preventDefault(); break;
            }
        } else if (ctrl && e.shiftKey) {
            if (e.key.toLowerCase() === 'z') { redo(); e.preventDefault(); }
        }
    }, [undo, redo, selectAll, deleteSelected, handleSave, editLocked]);

    useEffect(() => {
        document.addEventListener('keydown', handleKeyDown);
        return () => document.removeEventListener('keydown', handleKeyDown);
    }, [handleKeyDown]);

    // Clear the side-panel slot only when the tab actually unmounts.
    // The previous pattern (cleanup → setContent on every dep change)
    // forced the panel to unmount and remount, blowing away its
    // internal state — including the `dispatchedIppName` that drives
    // the post-dispatch transition to the 'results' card.
    useEffect(() => clearContent, [clearContent]);

    // Push the latest panel JSX into the slot. setContent replaces the
    // stored node atomically, so React reconciles into the same panel
    // instance (state preserved) instead of remounting.
    useEffect(() => {
        if (readOnly) {
            setContent(
                <Alert severity="info" sx={{ m: 2 }}>
                    View only: you can look at the saved particle picks in this session,
                    but not run picking or change them.
                </Alert>
            );
            return;
        }
        setContent(
            <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1.5, p: 1.5, height: '100%', minHeight: 0 }}>
            <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.75, flexShrink: 0 }}>
            <Box sx={{ flex: 1, display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 0.5, p: 0.5, borderRadius: 2, bgcolor: 'background.default' }} role="tablist">
                {(['settings', 'statistics'] as const).map((t) => (
                    <Button key={t} role="tab" aria-selected={panelTab === t} size="small"
                        variant={panelTab === t ? 'contained' : 'text'}
                        onClick={() => setPanelTab(t)}
                        sx={{ opacity: t === 'settings' && !settingsEnabled ? 0.6 : 1 }}>
                        {t === 'settings' ? 'Settings' : 'Statistics'}
                    </Button>
                ))}
            </Box>
            <Tooltip title="Close the panel">
                <IconButton size="small" aria-label="Close panel" data-testid="panel-close" onClick={() => togglePanel('settings')}>
                    <CloseIcon fontSize="small" />
                </IconButton>
            </Tooltip>
            </Box>
            {panelTab === 'statistics' && (
                <Box sx={{ flex: 1, minHeight: 0, overflow: 'auto' }}>
                <PickStatistics imageName={selectedImage?.name ?? ''} imageRows={imageRows} />
                </Box>
            )}
            {panelTab === 'settings' && !settingsEnabled && (
                <Alert severity="info" icon={false} data-testid="settings-off">
                    <Typography variant="subtitle2">No settings for picks by hand</Typography>
                    Settings are for auto-pick. To run one, click <strong>Auto-pick</strong> above the image.
                </Alert>
            )}
            <Box sx={{ display: panelTab === 'settings' && settingsEnabled ? 'flex' : 'none', flexDirection: 'column', flex: 1, minHeight: 0, mx: -1.5, mb: -1.5 }}>
            <ParticleSettingsPanel
                open={settingsOpen}
                pickerParams={pickerParams}
                onPickerParamsChange={setPickerParams}
                onRun={runAutoPicking}
                onDispatch={(targetBackend, ippName) => dispatchPick({ targetBackend, ippName })}
                onRunBatch={sessionName ? (backend) => { setBatchBackend(backend); setBatchDialogOpen(true); } : undefined}
                isRunning={isAutoPickingRunning}
                onPreviewParticles={(pts, shape) => {
                    // Picks are measured on the full image: size the canvas to it.
                    if (shape && shape[0] > 0 && shape[1] > 0) setImageShape(shape);
                    // Show the preview next to the layer's own picks (a retune
                    // replaces the previous preview), so Discard gets them back.
                    setPreviewParticles(pts);
                    handleParticlesUpdate([...particles.filter((p) => !isPreviewPick(p)), ...pts]);
                }}
                externalAction={previewAction}
                onAcceptParticles={async (backend) => {
                    // Save keeps the preview as a new set with a timestamped name.
                    const name = await keepPreview(backend);
                    setPreviewParticles(null);
                    setLastResultCount(null);
                    showSnackbar(name
                        ? `Picks saved to “${name}”`
                        : 'Could not save the picks. Try Accept again.',
                        name ? 'success' : 'error');
                }}
                onDiscardParticles={() => {
                    const kept = particles.filter((p) => !isPreviewPick(p));
                    handleParticlesUpdate(kept);
                    setPreviewParticles(null);
                    setLastResultCount(null);
                }}
                imageName={selectedImage?.name || null}
                sessionName={sessionName}
                autoPickingProgress={autoPickingProgress}
                resultCount={lastResultCount}
                ippName={selectedParticlePicking?.name ?? undefined}
                currentParticleCount={particles.length}
                currentParticles={particles}
            />
            </Box>
            </Box>
        );
    // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [settingsOpen, pickerParams, isAutoPickingRunning, autoPickingProgress, lastResultCount,
        particles, selectedImage, previewParticles, sessionName, selectedParticlePicking?.name, readOnly,
        panelTab, settingsEnabled, previewAction, sessionRuns.runs, sessionRuns.loading, sessionRuns.error, records]);

    const handleExportCoco = async () => {
        if (!selectedParticlePicking?.oid) {
            showSnackbar('No picking record selected', 'warning');
            return;
        }
        try {
            const token = localStorage.getItem('access_token');
            const headers: Record<string, string> = token ? { Authorization: `Bearer ${token}` } : {};
            const url = `${settings.ConfigData.SERVER_API_URL}/particle-picking/records/${selectedParticlePicking.oid}/coco?radius=${PARTICLE_RADIUS}`;
            const res = await fetch(url, { headers });
            if (!res.ok) {
                const err = await res.json().catch(() => ({ detail: res.statusText }));
                throw new Error(err.detail || `Server error ${res.status}`);
            }
            const coco = await res.json();
            const dataUri = `data:application/json;charset=utf-8,${  encodeURIComponent(JSON.stringify(coco, null, 2))}`;
            const link = document.createElement('a');
            link.setAttribute('href', dataUri);
            const safeName = (selectedParticlePicking.name || 'picking').replace(/[^a-z0-9._-]+/gi, '_');
            link.setAttribute('download', `${safeName}.coco.json`);
            link.click();
            showSnackbar(`Exported ${coco.annotations?.length ?? 0} particles as COCO`, 'success');
        } catch (err) {
            showSnackbar(`COCO export failed: ${apiErrorMessage(err, 'unknown error')}`, 'error');
        }
    };

    const toggleFullscreen = () => {
        if (!document.fullscreenElement) {
            document.documentElement.requestFullscreen();
            setIsFullscreen(true);
        } else {
            document.exitFullscreen();
            setIsFullscreen(false);
        }
    };

    return (
        <Stack spacing={0.75} sx={{ height: '100%' }}>
            {/* Picks on this image + how to make new ones */}
            {!isMobile && (
                <Stack direction="row" spacing={1} sx={{ alignItems: "center", minWidth: 0 }} data-testid="picks-row">
                    <PicksDropdown
                        sets={layers}
                        previewLabel={previewParticles ? 'Preview' : null}
                        onOpenSet={activateLayer}
                        onToggleVisible={layerPrefs.toggleVisible}
                        onToggleLock={toggleLock}
                        onDeleteSet={readOnly ? undefined : (oid) => setDeleteTarget(records.find((r) => r.oid === oid) ?? null)}
                    />
                    {/* What is on screen, kept to one compact control (no banner) */}
                    <Box data-testid="layer-status" sx={{ display: 'flex', alignItems: 'center', gap: 1, flexShrink: 0 }}>
                        {!readOnly && previewParticles && <>
                            <Chip size="small" color="warning" variant="outlined" label="Not saved yet" />
                            <Button size="small" color="inherit" onClick={() => setPreviewAction({ kind: 'discard', nonce: Date.now() })}>Discard</Button>
                            <Button size="small" variant="contained" color="warning" onClick={() => setPreviewAction({ kind: 'accept', nonce: Date.now() })}>Save</Button>
                        </>}
                        {!readOnly && !previewParticles && selectedParticlePicking && activeLocked && (
                            <Tooltip title={`“${selectedParticlePicking.name}” is locked so it can’t be changed by accident. Click to edit.`}>
                                <Button size="small" variant="outlined" startIcon={<LockIcon sx={{ fontSize: 14 }} />} aria-label="Edit" data-locked="true"
                                    onClick={() => toggleLock(selectedParticlePicking.oid)} sx={{ whiteSpace: 'nowrap' }}>Edit</Button>
                            </Tooltip>
                        )}
                        {!readOnly && !previewParticles && selectedParticlePicking && !activeLocked && activeAutomatic && (
                            <Tooltip title="Editing auto picks: same tools as picking by hand. Click Done to lock them again.">
                                <Button size="small" variant="contained" color="warning" onClick={() => toggleLock(selectedParticlePicking.oid)}>Done</Button>
                            </Tooltip>
                        )}
                        {!readOnly && !previewParticles && selectedParticlePicking && !activeLocked && (
                            saveState === 'error' ? (
                                <Button size="small" color="error" onClick={async () => {
                                    setSaveState('saving');
                                    const ok = await handleSave();
                                    setSaveState(ok === false ? 'error' : 'saved');
                                }}>Couldn’t save · Retry</Button>
                            ) : (
                                <Typography variant="caption" data-save-state={saveState} sx={{ color: 'text.secondary', whiteSpace: 'nowrap' }}>
                                    {saveState === 'saving' || saveState === 'unsaved' ? 'Saving…' : '✓ Saved'}
                                </Typography>
                            )
                        )}
                    </Box>
                    {!readOnly && !previewParticles && (
                        <Button variant="outlined" size="small" onClick={handleOpen} sx={{ whiteSpace: 'nowrap', flexShrink: 0 }}>+ Create new</Button>
                    )}
                    {!readOnly && !previewParticles && (
                        <Button variant="contained" size="small" sx={{ whiteSpace: 'nowrap', flexShrink: 0 }} onClick={() => {
                            setAutoPickMode(true);
                            setPanelTab('settings');
                            if (!settingsOpen) togglePanel('settings');
                        }}>Auto-pick</Button>
                    )}
                    <Box sx={{ flex: 1 }} />
                    {(selectedParticlePicking || previewParticles) && (
                        <Typography variant="caption" data-testid="count-badge"
                            title={`${(previewParticles ? previewParticles.length : particles.length).toLocaleString('en-US')} picks on this image${previewParticles ? '' : ` · ${sessionTotal != null ? sessionTotal.toLocaleString('en-US') : '…'} in session`}`} sx={{ color: 'text.secondary', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', minWidth: 0 }}>
                            <strong>{(previewParticles ? previewParticles.length : particles.length).toLocaleString('en-US')}</strong>{' picks on this image'}
                            {!previewParticles && <> · <strong>{sessionTotal != null ? sessionTotal.toLocaleString('en-US') : '…'}</strong> in session</>}
                        </Typography>
                    )}
                    {scaleUnknown && (
                        <Tooltip title="These picks were saved before Magellon stored the image size, so their true positions are unknown. They can't be exported. Make a new set to export them.">
                            <Typography variant="caption" data-testid="scale-unknown" sx={{ color: 'warning.main', whiteSpace: 'nowrap' }}>Scale unknown</Typography>
                        </Tooltip>
                    )}
                    <Tooltip title={settingsOpen ? 'Hide the side panel' : 'Show settings and statistics'}>
                        <IconButton size="small" data-testid="panel-toggle" aria-label={settingsOpen ? 'Hide panel' : 'Show panel'}
                            onClick={() => togglePanel('settings')} sx={{ flexShrink: 0, border: 1, borderColor: 'divider', borderRadius: 1.5 }}>
                            {settingsOpen ? <PanelCloseIcon fontSize="small" /> : <PanelOpenIcon fontSize="small" />}
                        </IconButton>
                    </Tooltip>
                </Stack>
            )}

            {/* Top Controls Bar */}
            <ParticleToolbar
                selectedParticlePicking={selectedParticlePicking}
                ImageParticlePickings={ImageParticlePickings}
                isIPPLoading={isIPPLoading}
                OnIppSelected={OnIppSelected}
                onRefresh={onParticlePickingLoad}
                onCreateNew={handleOpen}
                onSave={handleSave}
                onExportCoco={handleExportCoco}
                tool={editLocked ? 'pan' : tool}
                onToolChange={setTool}
                onUndo={undo}
                onRedo={redo}
                canUndo={historyIndex > 0}
                canRedo={historyIndex < history.length - 1}
                onSelectAll={selectAll}
                onCopy={copySelected}
                onPaste={pasteParticles}
                onDelete={deleteSelected}
                hasSelection={selectedParticles.size > 0}
                hasCopied={copiedParticles.length > 0}
                zoom={zoom}
                onZoomIn={() => setZoom(prev => Math.min(prev * 1.2, 5))}
                onZoomOut={() => setZoom(prev => Math.max(prev / 1.2, 0.2))}
                onZoomReset={() => setZoom(1)}
                showGrid={showGrid}
                onToggleGrid={() => setShowGrid(!showGrid)}
                onAutoPickRun={runAutoPicking}
                isAutoPickingRunning={isAutoPickingRunning}
                particleRadius={PARTICLE_RADIUS}
                particleRadiusMax={PARTICLE_RADIUS_MAX}
                onParticleRadiusChange={handleParticleRadiusChange}
                onSettingsOpen={() => togglePanel('settings')}
                onHelpOpen={() => setHelpOpen(true)}
                isMobile={isMobile}
                isFullscreen={isFullscreen}
                onToggleFullscreen={toggleFullscreen}
                readOnly={editLocked}
                hideRecordSelect={!isMobile}
                pixelSize={validPixelSize}
                classControl={(() => {
                    const selected = selectedParticles.size;
                    const cls = particleClasses.find((c) => c.id === activeClass);
                    return (
                        <Stack direction="row" spacing={0.75} sx={{ alignItems: "center" }} data-testid="class-control">
                            <Box sx={{ width: 10, height: 10, borderRadius: '50%', border: `3px solid ${selected ? '#fbbf24' : cls?.color}` }} />
                            <Typography variant="caption" sx={{ color: selected ? 'warning.main' : 'text.secondary', whiteSpace: 'nowrap' }}>
                                {selected ? `Mark ${selected} selected as` : 'Class for new picks'}
                            </Typography>
                            <Select
                                size="small"
                                value={selected ? '' : activeClass}
                                displayEmpty
                                onChange={(e) => {
                                    const id = String(e.target.value);
                                    if (!id) return;
                                    if (selected) {
                                        handleParticlesUpdate(particles.map((p) => (selectedParticles.has(p.id || '') ? { ...p, class: id } : p)));
                                        setSelectedParticles(new Set());
                                        showSnackbar(`${selected} picks marked ${particleClasses.find((c) => c.id === id)?.name}`, 'success');
                                    } else {
                                        // Choosing a class for new picks means adding them.
                                        setActiveClass(id);
                                        setTool('add');
                                    }
                                }}
                                inputProps={{ 'aria-label': selected ? 'Mark selected picks as' : 'Class for new picks' }}
                                sx={{ height: 28, fontSize: '0.75rem', minWidth: 130 }}
                            >
                                {selected > 0 && <MenuItem value=""><em>Choose…</em></MenuItem>}
                                {particleClasses.map((c) => (
                                    <MenuItem key={c.id} value={c.id} sx={{ fontSize: '0.8rem' }}>{c.name}</MenuItem>
                                ))}
                            </Select>
                        </Stack>
                    );
                })()}
            />

            {/* Auto-picking Progress — indeterminate: the sync endpoint
                doesn't stream progress, and showing 0→100 was fake. */}
            {isAutoPickingRunning && (
                <LinearProgress sx={{ mb: 1 }} />
            )}

            {/* Main Canvas + Stats Sidebar */}
            <Paper
                elevation={2}
                sx={{
                    flex: 1,
                    position: 'relative',
                    overflow: 'hidden',
                    backgroundColor: theme.palette.grey[900],
                    borderRadius: 2,
                    display: 'flex',
                }}
            >
                <Box sx={{ flex: 1, minWidth: 0, height: '100%', position: 'relative' }}>
                    <ParticleCanvas
                        imageUrl={
                            selectedImage?.name
                                ? `${BASE_URL}/image_thumbnail?name=${encodeURIComponent(selectedImage.name)}&sessionName=${encodeURIComponent(sessionName)}`
                                : ''
                        }
                        width={imageShape ? imageShape[1] : (isMobile ? 300 : 1024)}
                        height={imageShape ? imageShape[0] : (isMobile ? 300 : 1024)}
                        particles={particles}
                        selectedParticles={selectedParticles}
                        tool={editLocked || !imageShape ? 'pan' : tool}
                        particleRadius={PARTICLE_RADIUS}
                        particleOpacity={PARTICLE_OPACITY}
                        showGrid={showGrid}
                        showCrosshair={SHOW_CROSSHAIR}
                        zoom={zoom}
                        activeClass={activeClass}
                        particleClasses={particleClasses}
                        onParticlesUpdate={editLocked || !imageShape ? () => {} : handleParticlesUpdate}
                        overlays={previewParticles ? [] : overlays}
                        layerName={previewParticles ? 'Preview' : selectedParticlePicking?.name ?? undefined}
                        pixelSize={scaleUnknown ? undefined : validPixelSize}
                        onSelectedParticlesUpdate={setSelectedParticles}
                        onShowSnackbar={showSnackbar}
                        onImageNaturalSize={setNaturalShape}
                        onSam2Click={sam2Click}
                        sam2MaskPolygon={sam2MaskPolygon}
                        isSam2Loading={isSam2Loading}
                    />
                </Box>

                {/* Floating Action Buttons */}
                <SpeedDial
                    ariaLabel="Particle picking actions"
                    sx={{ position: 'absolute', bottom: 16, right: 16 }}
                    icon={<SpeedDialIcon />}
                    direction={isMobile ? "up" : "left"}
                >
                    {!readOnly && (
                    <SpeedDialAction
                        icon={<SaveIcon />}
                        title="Save (Ctrl+S)"
                        slotProps={{
                            fab: {
                                onClick: () => {
                                    handleSave();
                                    showSnackbar('Particles saved', 'success');
                                },
                            },
                        }}
                    />
                    )}
                    <SpeedDialAction
                        icon={<DownloadIcon />}
                        title="Export Particles"
                        slotProps={{ fab: { onClick: exportParticles } }}
                    />
                    {!readOnly && (
                    <SpeedDialAction
                        icon={
                            <>
                                <input
                                    type="file"
                                    accept=".json"
                                    onChange={importParticles}
                                    style={{ display: 'none' }}
                                    id="import-particles"
                                />
                                <label htmlFor="import-particles" style={{ cursor: 'pointer' }}>
                                    <UploadIcon />
                                </label>
                            </>
                        }
                        title="Import Particles"
                        slotProps={{
                            fab: {
                                onClick: () => document.getElementById('import-particles')?.click(),
                            },
                        }}
                    />
                    )}
                    {!readOnly && (
                    <SpeedDialAction
                        icon={<AutoFixHighIcon />}
                        title="Run Auto-picking"
                        slotProps={{ fab: { onClick: runAutoPicking } }}
                    />
                    )}
                </SpeedDial>
            </Paper>

            {/* Settings panel content — registered into SidePanelArea slot */}

            {/* Help Dialog */}
            <ParticleHelpDialog
                open={helpOpen}
                onClose={() => setHelpOpen(false)}
            />

            {/* Batch Run Dialog */}
            <BatchRunDialog
                open={batchDialogOpen}
                onClose={() => setBatchDialogOpen(false)}
                sessionName={sessionName}
                currentImage={selectedImage}
                selectedBackend={batchBackend}
                pickerParams={pickerParams}
                onComplete={(res) => {
                    showSnackbar(
                        `Batch complete — ${res.succeeded}/${res.total} succeeded`,
                        res.failed > 0 ? 'warning' : 'success',
                    );
                    onParticlePickingLoad();
                }}
            />

            {/* Confirm before deleting a set of picks */}
            <Dialog open={!!deleteTarget} onClose={() => !deleting && setDeleteTarget(null)}>
                <DialogTitle>Delete “{deleteTarget?.name}”?</DialogTitle>
                <DialogContent>
                    <Typography variant="body2">
                        This deletes these picks on this image for good. It can’t be undone.
                    </Typography>
                </DialogContent>
                <DialogActions>
                    <Button onClick={() => setDeleteTarget(null)} disabled={deleting}>Cancel</Button>
                    <Button color="error" variant="contained" onClick={confirmDelete} disabled={deleting} data-testid="confirm-delete">
                        {deleting ? 'Deleting…' : 'Delete'}
                    </Button>
                </DialogActions>
            </Dialog>

            {/* Particle Session Dialog */}
            <ParticleSessionDialog
                open={isParticlePickingDialogOpen}
                onClose={handleClose}
                ImageDto={selectedImage!}
                existingNames={records.map((r) => r.name ?? '')}
                onCreated={(record) => {
                    // A set made by hand starts unlocked, with the Add tool on.
                    layerPrefs.setLocked(record.oid, false);
                    setAutoPickMode(false);
                    setPanelTab('statistics');
                    setTool('add');
                    // Picks already on the image (e.g. made before creating the
                    // record) go into the new record instead of being cleared.
                    const carried = particles.length > 0 && !selectedParticlePicking ? particles : [];
                    setSelectedParticlePicking({
                        ...record,
                        data_json: carried,
                        temp: JSON.stringify(carried),
                    } as ParticlePickingDto);
                    void onParticlePickingLoad();
                    showSnackbar(carried.length
                        ? `Created “${record.name}” with ${carried.length} picks. They save automatically.`
                        : `Created “${record.name}”. Click particles to add them; they save automatically.`, 'success');
                }}
            />

            {/* Snackbar for notifications */}
            <Snackbar
                open={snackbar.open}
                autoHideDuration={3000}
                onClose={() => setSnackbar({ ...snackbar, open: false })}
                anchorOrigin={{ vertical: 'bottom', horizontal: 'left' }}
            >
                <Alert
                    onClose={() => setSnackbar({ ...snackbar, open: false })}
                    severity={snackbar.severity}
                    sx={{ width: '100%' }}
                >
                    {snackbar.message}
                </Alert>
            </Snackbar>
        </Stack>
    );
};
