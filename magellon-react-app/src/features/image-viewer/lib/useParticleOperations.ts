import { fetchImageShape } from '../../particle-picking/api/ParticlePickingRestService.ts';
import type React from 'react';
import { useState, useEffect, useCallback, useRef } from 'react';
import type { ParticlePickingDto } from '../../../entities/particle-picking/types.ts';
import type ImageInfoDto from '../../../entities/image/types.ts';
import { settings } from '../../../shared/config/settings.ts';
import { apiErrorMessage } from '../../../shared/api/apiError.ts';
import { useImageViewerStore } from '../model/imageViewerStore.ts';
import { pickDrafts, picksDiffer } from '../model/pickDrafts.ts';

// API path for the particle-picking feature endpoints. Lifted from
// the legacy ``/plugins/pp/template-pick`` URL in PI-4 — these aren't
// "plugin" endpoints, they're particle-picking features that happen
// to use template matching today.
export const TEMPLATE_PICKER_PATH = '/particle-picking';

export interface Point {
    x: number;
    y: number;
    id?: string;
    confidence?: number;
    score?: number;
    radius?: number;
    type?: 'manual' | 'auto' | 'suggested';
    class?: string;
    timestamp?: number;
}

export interface ParticleClass {
    id: string;
    name: string;
    color: string;
    count: number;
    visible: boolean;
    icon?: React.ReactNode;
}

export interface PickDispatchResponse {
    queued: boolean;
    target_backend: string;
    message: string;
    job_id: string;
    task_id: string;
}

export type Tool = 'add' | 'remove' | 'select' | 'move' | 'box' | 'auto' | 'brush' | 'pan' | 'lasso' | 'sam2' | 'ruler';
export type ViewMode = 'normal' | 'overlay' | 'heatmap' | 'comparison';

export function clampConfidence(value: unknown, fallback = 1): number {
    const n = typeof value === 'number' ? value : Number(value);
    if (!Number.isFinite(n)) return fallback;
    return Math.max(0, Math.min(n, 1));
}

export function confidenceFromScore(score: unknown, isLogLikelihood = false): number {
    const n = typeof score === 'number' ? score : Number(score);
    if (!Number.isFinite(n)) return 0;
    if (!isLogLikelihood) return clampConfidence(n, 0);
    if (n >= 0) {
        const z = Math.exp(-n);
        return 1 / (1 + z);
    }
    const z = Math.exp(n);
    return z / (1 + z);
}

export function pointRadius(point: Point, fallback: number): number {
    return typeof point.radius === 'number' && Number.isFinite(point.radius) && point.radius > 0
        ? point.radius
        : fallback;
}

interface UseParticleOperationsParams {
    selectedParticlePicking: ParticlePickingDto | null;
    handleIppUpdate: (ipp: ParticlePickingDto) => void;
    selectedImage: ImageInfoDto | null;
    sessionName?: string;
    particleClasses: ParticleClass[];
    setParticleClasses: React.Dispatch<React.SetStateAction<ParticleClass[]>>;
    /** All algorithm params as a flat dict (driven by schema) */
    pickerParams: Record<string, unknown>;
    showSnackbar: (message: string, severity: 'success' | 'error' | 'info' | 'warning') => void;
    /** Called after a successful run-and-save so the IPP dropdown refreshes. */
    onIppSaved?: (ippOid: string, ippName: string) => void;
    /** Called periodically during RMQ dispatch polling to refresh the IPP list.
     *  May return the updated list so the poller can detect when the new IPP appeared. */
    onRefreshIppList?: () => Promise<ParticlePickingDto[] | undefined> | void;
    /** The image's records as saved on the server, to tell unsaved picks apart. */
    savedPickings?: ParticlePickingDto[] | null;
}

export function useParticleOperations({
    selectedParticlePicking,
    handleIppUpdate,
    selectedImage,
    sessionName,
    particleClasses,
    setParticleClasses,
    pickerParams,
    showSnackbar,
    onIppSaved,
    onRefreshIppList,
    savedPickings,
}: UseParticleOperationsParams) {
    const { setSelectedParticlePicking } = useImageViewerStore();
    const [particles, setParticles] = useState<Point[]>([]);
    const [selectedParticles, setSelectedParticles] = useState<Set<string>>(new Set());
    const [history, setHistory] = useState<Point[][]>([[]]);
    const [historyIndex, setHistoryIndex] = useState(0);
    const [copiedParticles, setCopiedParticles] = useState<Point[]>([]);
    const [isAutoPickingRunning, setIsAutoPickingRunning] = useState(false);
    const [autoPickingProgress, setAutoPickingProgress] = useState(0);
    const [isSam2Loading, setIsSam2Loading] = useState(false);
    const [sam2MaskPolygon, setSam2MaskPolygon] = useState<number[][]>([]);
    // [height, width] of the coord space particles live in — set by the picker
    // backend so the canvas can size its viewBox to match particle positions.
    const [knownShape, setImageShape] = useState<[number, number] | null>(null);
    // The image's real size, the screen picture's size (only a stand-in), and
    // whether these are old hand picks whose scale was never recorded.
    const [realShape, setRealShape] = useState<[number, number] | null>(null);
    const [realShapeFailed, setRealShapeFailed] = useState(false);
    const [naturalShape, setNaturalShape] = useState<[number, number] | null>(null);
    const [scaleUnknown, setScaleUnknown] = useState(false);
    const imageShape = knownShape
        ?? (scaleUnknown || realShapeFailed ? naturalShape : realShape);

    useEffect(() => {
        const oid = selectedImage?.oid;
        let current = true;
        setRealShape(null);
        setRealShapeFailed(false);
        setNaturalShape(null);
        if (!oid) return;
        fetchImageShape(oid)
            .then((shape) => { if (current) setRealShape(shape); })
            .catch(() => { if (current) setRealShapeFailed(true); });
        return () => { current = false; };
    }, [selectedImage?.oid]);

    // Prevents the "update IPP on particles change" effect from firing when
    // particles were just loaded from the IPP (not modified by the user).
    const isLoadingFromIpp = useRef(false);
    const lastImageIdRef = useRef<string | null | undefined>(undefined);
    // Latest picks / record / saved copies, read when the image changes.
    const particlesRef = useRef<Point[]>([]);
    particlesRef.current = particles;
    const recordRef = useRef<ParticlePickingDto | null>(null);
    recordRef.current = selectedParticlePicking;
    const savedPickingsRef = useRef(savedPickings);
    savedPickingsRef.current = savedPickings;

    /** Whether the picks on screen differ from what the server has. */
    const hasUnsavedPicks = useCallback((): boolean => {
        const record = recordRef.current;
        const current = particlesRef.current;
        if (!record) return current.length > 0;
        const saved = savedPickingsRef.current?.find((r) => r.oid === record.oid);
        return picksDiffer(current, (saved?.data_json as Point[] | undefined) ?? []);
    }, []);

    const [stats, setStats] = useState({
        total: 0,
        manual: 0,
        auto: 0,
        avgConfidence: 0,
        particlesPerClass: {} as Record<string, number>
    });

    // Latest-ref so updateStats can read class IDs without taking
    // particleClasses as a useCallback dep. Without this the closure
    // identity churns on every setParticleClasses() call (prev.map()
    // always returns a new array), which propagated into effects that
    // listed updateStats in their dep list and re-fired them
    // unboundedly — that loop blew up MUI's SpeedDial+useForkRef
    // chain with "Maximum update depth exceeded" after RMQ polling
    // populated selectedParticlePicking.
    const particleClassesRef = useRef(particleClasses);
    particleClassesRef.current = particleClasses;

    const updateStats = useCallback((particleList: Point[]) => {
        const manual = particleList.filter(p => p.type === 'manual').length;
        const auto = particleList.filter(p => p.type === 'auto').length;
        const avgConfidence = particleList.length > 0
            ? particleList.reduce((sum, p) => sum + clampConfidence(p.confidence), 0) / particleList.length
            : 0;

        const particlesPerClass: Record<string, number> = {};
        for (const cls of particleClassesRef.current) {
            particlesPerClass[cls.id] = particleList.filter(p => (p.class || '1') === cls.id).length;
        }

        setStats({
            total: particleList.length,
            manual,
            auto,
            avgConfidence,
            particlesPerClass,
        });

        setParticleClasses(prev => {
            let changed = false;
            const next = prev.map(cls => {
                const count = particlesPerClass[cls.id] || 0;
                if (cls.count === count) return cls;
                changed = true;
                return { ...cls, count };
            });
            return changed ? next : prev;
        });
    }, [setParticleClasses]);

    // Image changes must never carry particle overlays across. Clear both
    // local layer state and the globally-selected IPP immediately.
    useEffect(() => {
        const imageId = selectedImage?.oid ?? null;
        if (lastImageIdRef.current === undefined) {
            lastImageIdRef.current = imageId;
            return;
        }
        if (lastImageIdRef.current === imageId) return;

        // Keep the picks the user hasn't saved (hand edits, or a preview)
        // for the image they are leaving; they come back with it.
        const leaving = lastImageIdRef.current;
        const record = recordRef.current;
        if (leaving && (!record || record.image_id === leaving) && hasUnsavedPicks()) {
            pickDrafts.set(leaving, {
                recordOid: record?.oid ?? null,
                recordName: record?.name ?? null,
                particles: particlesRef.current,
            });
            showSnackbar('Unsaved picks are kept for that image while this page is open. '
                + 'Go back and Save (Ctrl+S) to keep them.', 'info');
        }

        lastImageIdRef.current = imageId;
        isLoadingFromIpp.current = true;
        setParticles([]);
        setSelectedParticles(new Set());
        setHistory([[]]);
        setHistoryIndex(0);
        setImageShape(null); setScaleUnknown(false);
        setIsAutoPickingRunning(false);
        setAutoPickingProgress(0);
        setSelectedParticlePicking(null);
        updateStats([]);
    }, [selectedImage?.oid, setSelectedParticlePicking, updateStats]);

    // Load particles when IPP changes
    useEffect(() => {
        if (
            selectedParticlePicking?.image_id &&
            selectedImage?.oid &&
            selectedParticlePicking.image_id !== selectedImage.oid
        ) {
            isLoadingFromIpp.current = true;
            setParticles([]);
            setSelectedParticles(new Set());
            setHistory([[]]);
            setHistoryIndex(0);
            setImageShape(null); setScaleUnknown(false);
            updateStats([]);
            setSelectedParticlePicking(null);
            return;
        }

        // The size these picks were measured on, saved with them.
        let shape: [number, number] | null = null;
        if (selectedParticlePicking) {
            try {
                const meta = JSON.parse(selectedParticlePicking.data || '{}');
                if (Array.isArray(meta.image_shape) && meta.image_shape.length === 2) {
                    shape = [meta.image_shape[0], meta.image_shape[1]];
                }
            } catch { /* ignore malformed data */ }
            const saved = savedPickingsRef.current?.find((r) => r.oid === selectedParticlePicking.oid);
            const savedPicks = (saved?.data_json as Point[] | undefined) ?? [];
            // Older hand picks were saved without it: don't guess.
            setScaleUnknown(!shape && savedPicks.some((p) => p.type === 'manual'));
            setImageShape(shape);
        }

        const draft = pickDrafts.get(selectedImage?.oid);
        if (selectedParticlePicking && draft && draft.recordOid === selectedParticlePicking.oid) {
            // Unsaved picks left on this image: show them, and let the
            // record sync them so Save stores them.
            isLoadingFromIpp.current = false;
            setParticles(draft.particles);
            setHistory([[...draft.particles]]);
            setHistoryIndex(0);
            updateStats(draft.particles);
            showSnackbar(`Restored ${draft.particles.length} unsaved picks in "${draft.recordName ?? 'this record'}". `
                + 'Save (Ctrl+S) to keep them.', 'warning');
            return;
        }

        if (selectedParticlePicking?.data_json) {
            try {
                const parsedParticles = (selectedParticlePicking.data_json as Point[]).map((p) => {
                    const radius = Number(p.radius);
                    return {
                        ...p,
                        confidence: typeof p.confidence === 'number' ? clampConfidence(p.confidence, 0) : p.confidence,
                        radius: Number.isFinite(radius) && radius > 0 ? radius : undefined,
                    };
                });
                isLoadingFromIpp.current = true;
                setParticles(parsedParticles);
                updateStats(parsedParticles);
            } catch (error) {
                console.error('Error parsing particles:', error);
                showSnackbar('Error loading particles', 'error');
            }
        } else if (!selectedParticlePicking && draft && draft.recordOid === null) {
            // A preview made without a record: show it again.
            isLoadingFromIpp.current = true;
            setParticles(draft.particles);
            setHistory([[...draft.particles]]);
            setHistoryIndex(0);
            updateStats(draft.particles);
            showSnackbar('Restored the unsaved preview for this image. '
                + 'Choose or create a picking record and Save to keep it.', 'warning');
        } else {
            isLoadingFromIpp.current = true;
            setParticles([]);
            setHistory([[]]);
            setHistoryIndex(0);
            setImageShape(null); setScaleUnknown(false);
        }
    }, [selectedParticlePicking?.oid, selectedImage?.oid, setSelectedParticlePicking, updateStats]); // eslint-disable-line react-hooks/exhaustive-deps

    // Closing or reloading the page loses unsaved picks: ask first.
    useEffect(() => {
        const warn = (e: BeforeUnloadEvent) => {
            if (pickDrafts.size() > 0 || hasUnsavedPicks()) {
                e.preventDefault();
                e.returnValue = '';
            }
        };
        window.addEventListener('beforeunload', warn);
        return () => window.removeEventListener('beforeunload', warn);
    }, [hasUnsavedPicks]);

    // Sync the store's selectedParticlePicking when the user edits particles.
    // Skip when particles were just loaded from the IPP to avoid an
    // infinite loop: load → update store → load → update store → …
    useEffect(() => {
        if (isLoadingFromIpp.current) {
            isLoadingFromIpp.current = false;
            return;
        }
        if (selectedParticlePicking) {
            const updatedIpp = {
                ...selectedParticlePicking,
                data_json: particles,
                temp: JSON.stringify(particles),
                image_shape: scaleUnknown ? null : imageShape,
            };
            handleIppUpdate(updatedIpp);
        }
    }, [particles]); // eslint-disable-line react-hooks/exhaustive-deps

    const addToHistory = (newParticles: Point[]) => {
        const newHistory = history.slice(0, historyIndex + 1);
        newHistory.push([...newParticles]);
        setHistory(newHistory);
        setHistoryIndex(newHistory.length - 1);
    };

    const undo = () => {
        if (historyIndex > 0) {
            const newIndex = historyIndex - 1;
            setHistoryIndex(newIndex);
            setParticles(history[newIndex]);
            updateStats(history[newIndex]);
            showSnackbar('Undo', 'info');
        }
    };

    const redo = () => {
        if (historyIndex < history.length - 1) {
            const newIndex = historyIndex + 1;
            setHistoryIndex(newIndex);
            setParticles(history[newIndex]);
            updateStats(history[newIndex]);
            showSnackbar('Redo', 'info');
        }
    };

    const selectAll = () => {
        const allIds = new Set(particles.map(p => p.id || ''));
        setSelectedParticles(allIds);
        showSnackbar(`Selected ${particles.length} particles`, 'info');
    };

    const deselectAll = () => {
        setSelectedParticles(new Set());
    };

    const deleteSelected = () => {
        const newParticles = particles.filter(p => !selectedParticles.has(p.id || ''));
        setParticles(newParticles);
        addToHistory(newParticles);
        setSelectedParticles(new Set());
        updateStats(newParticles);
        showSnackbar(`Deleted ${selectedParticles.size} particles`, 'success');
    };

    const copySelected = () => {
        const selected = particles.filter(p => selectedParticles.has(p.id || ''));
        setCopiedParticles(selected);
        showSnackbar(`Copied ${selected.length} particles`, 'success');
    };

    const pasteParticles = () => {
        if (copiedParticles.length === 0) return;

        const offset = 20;
        const newParticles = copiedParticles.map(p => ({
            ...p,
            id: `particle-${Date.now()}-${Math.random()}`,
            x: p.x + offset,
            y: p.y + offset
        }));

        const updatedParticles = [...particles, ...newParticles];
        setParticles(updatedParticles);
        addToHistory(updatedParticles);
        updateStats(updatedParticles);
        showSnackbar(`Pasted ${newParticles.length} particles`, 'success');
    };

    const runAutoPicking = async () => {
        if (!selectedImage?.name) {
            showSnackbar('No image selected for auto-picking', 'warning');
            return;
        }

        const templatePaths = (pickerParams.template_paths as string[] | undefined) || [];
        if (templatePaths.length === 0) {
            showSnackbar('No templates configured. Open Settings to add template files.', 'warning');
            return;
        }

        setIsAutoPickingRunning(true);

        const API_URL = settings.ConfigData.SERVER_API_URL;
        const token = localStorage.getItem('access_token');
        const authHeader: Record<string, string> = token ? { Authorization: `Bearer ${token}` } : {};

        // Image oid + session name together mean the image lives in our DB — go
        // through run-and-save so the result persists as an ImageMetaData row
        // (plugin_id=pp). Without both, fall back to the stateless sync call.
        const hasDbImage = !!(selectedImage.oid && sessionName);

        try {
            const picker_params: Record<string, unknown> = { ...pickerParams };
            delete picker_params.image_path;
            Object.keys(picker_params).forEach((k) => {
                if (picker_params[k] === null || picker_params[k] === undefined) delete picker_params[k];
            });

            let autoParticles: Point[] = [];
            let savedIpp: { oid: string; name: string } | null = null;

            if (hasDbImage) {
                const body = {
                    session_name: sessionName!,
                    image_oid: selectedImage.oid,
                    ipp_name: selectedParticlePicking?.name || `Auto-pick ${new Date().toISOString().slice(0, 16)}`,
                    picker_params,
                };
                const response = await fetch(`${API_URL}${TEMPLATE_PICKER_PATH}/run-and-save`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', ...authHeader },
                    body: JSON.stringify(body),
                });
                if (!response.ok) {
                    const errData = await response.json().catch(() => ({ detail: response.statusText }));
                    throw new Error(errData.detail || `Server error ${response.status}`);
                }
                const result = await response.json();
                if (Array.isArray(result.image_shape) && result.image_shape.length === 2) {
                    setImageShape([result.image_shape[0], result.image_shape[1]]);
                }
                savedIpp = { oid: result.ipp_oid, name: result.ipp_name };

                // Fetch the saved data_json to render the newly-saved points.
                const fetchUrl = `${API_URL}${TEMPLATE_PICKER_PATH}`; // unused; we load via /web below
                // The saved Point objects live in data_json — reload so the
                // state matches what's in the DB and the dropdown entry.
                void fetchUrl;
                // Fall through: onIppSaved triggers a refresh in the caller, so
                // we just drop the preview points and let the reload repopulate.
            } else {
                // No DB image — use the stateless sync endpoint and keep
                // particles in local state only (e.g. the plugin test page).
                const payload: Record<string, unknown> = { ...picker_params };
                // For the stateless path the caller is responsible for providing
                // an image_path; preserve whatever was passed in pickerParams.
                if (pickerParams.image_path) payload.image_path = pickerParams.image_path;
                const response = await fetch(`${API_URL}${TEMPLATE_PICKER_PATH}`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', ...authHeader },
                    body: JSON.stringify(payload),
                });
                if (!response.ok) {
                    const errData = await response.json().catch(() => ({ detail: response.statusText }));
                    throw new Error(errData.detail || `Server error ${response.status}`);
                }
                const result = await response.json();
                if (Array.isArray(result.image_shape) && result.image_shape.length === 2) {
                    setImageShape([result.image_shape[0], result.image_shape[1]]);
                }
                const threshold = Number(pickerParams.threshold ?? 0.4);
                autoParticles = (result.particles || []).map((p: { x: number; y: number; score?: number; radius?: number }, idx: number) => {
                    const score = Number(p.score ?? 0);
                    const radius = Number(p.radius);
                    return {
                        x: p.x,
                        y: p.y,
                        id: `auto-${Date.now()}-${idx}`,
                        type: 'auto' as const,
                        confidence: confidenceFromScore(score),
                        score,
                        radius: Number.isFinite(radius) && radius > 0 ? radius : undefined,
                        class: score >= threshold ? '1' : '4',
                        timestamp: Date.now(),
                    };
                });

                const updatedParticles = [...particles, ...autoParticles];
                setParticles(updatedParticles);
                addToHistory(updatedParticles);
                updateStats(updatedParticles);
            }

            if (savedIpp) {
                showSnackbar(`Auto-picking saved as "${savedIpp.name}"`, 'success');
                onIppSaved?.(savedIpp.oid, savedIpp.name);
            } else {
                showSnackbar(`Auto-picking completed — ${autoParticles.length} particles detected`, 'success');
            }

        } catch (err) {
            console.error('Auto-picking failed:', err);
            showSnackbar(`Auto-picking failed: ${apiErrorMessage(err, 'unknown error')}`, 'error');
        } finally {
            setIsAutoPickingRunning(false);
        }
    };

    /** Dispatch a picking task via RMQ (fire-and-forget). Polls for the IPP
     *  to appear in the dropdown; works for all backends including RMQ-only
     *  ones (Topaz) that have no HTTP SYNC endpoint. */
    const dispatchPick = async ({
        targetBackend,
        ippName,
    }: {
        targetBackend: string;
        ippName: string;
    }): Promise<PickDispatchResponse | null> => {
        if (!selectedImage?.name) {
            showSnackbar('No image selected for picking', 'warning');
            return null;
        }
        if (!selectedImage.oid || !sessionName) {
            showSnackbar('Image must be part of a session to use RMQ dispatch', 'warning');
            return null;
        }

        if (targetBackend.toLowerCase().includes('template') || targetBackend.toLowerCase().includes('picker')) {
            const tpaths = (pickerParams.template_paths as string[] | undefined) || [];
            if (tpaths.length === 0) {
                showSnackbar('No templates configured. Open Settings to add template files.', 'warning');
                return null;
            }
        }

        const API_URL = settings.ConfigData.SERVER_API_URL;
        const token = localStorage.getItem('access_token');
        const authHeader: Record<string, string> = token ? { Authorization: `Bearer ${token}` } : {};

        setIsAutoPickingRunning(true);

        try {
            // Merge picker params as engine_opts so the plugin can model_validate them.
            const engineOpts: Record<string, unknown> = { ...pickerParams };
            delete engineOpts.image_path; // resolved server-side from image_id+session_name

            const body = {
                image_path: selectedImage.name,
                image_id: selectedImage.oid,
                session_name: sessionName,
                target_backend: targetBackend,
                ipp_name: ippName,
                engine_opts: engineOpts,
            };

            const res = await fetch(`${API_URL}${TEMPLATE_PICKER_PATH}/dispatch`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', ...authHeader },
                body: JSON.stringify(body),
            });

            if (!res.ok) {
                const err = await res.json().catch(() => ({ detail: res.statusText }));
                throw new Error(err.detail || `Server error ${res.status}`);
            }
            const result = await res.json() as PickDispatchResponse;

            showSnackbar(`Task queued (${targetBackend}) — results will appear in the IPP dropdown`, 'info');

            // Poll for the IPP record to appear — every 5s up to 20 times (100s).
            // Stops early when the named IPP appears and auto-selects it.
            let attempts = 0;
            const poll = async () => {
                attempts++;
                try {
                    const list = await onRefreshIppList?.();
                    if (Array.isArray(list)) {
                        const found = list.find(i => i.name === ippName);
                        if (found) {
                            setSelectedParticlePicking(found);
                            setIsAutoPickingRunning(false);
                            showSnackbar(`Picking complete — ${found.name} loaded`, 'success');
                            return;
                        }
                    }
                } catch { /* refetch errors are transient; keep polling */ }
                if (attempts < 60) {
                    setTimeout(poll, 5000);
                } else {
                    setIsAutoPickingRunning(false);
                    showSnackbar('Picking task running — refresh the IPP dropdown when done', 'info');
                }
            };
            setTimeout(poll, 5000);
            return result;

        } catch (err) {
            setIsAutoPickingRunning(false);
            showSnackbar(`Dispatch failed: ${apiErrorMessage(err, 'unknown error')}`, 'error');
            return null;
        }
    };

    /** Send a click to the SAM2 plugin and add the segmented particle. */
    const sam2Click = async (imageX: number, imageY: number) => {
        if (!selectedImage?.name) {
            showSnackbar('No image selected', 'warning');
            return;
        }
        setIsSam2Loading(true);
        setSam2MaskPolygon([]);

        const API_URL = settings.ConfigData.SERVER_API_URL;
        const token = localStorage.getItem('access_token');
        const authHeader: Record<string, string> = token ? { Authorization: `Bearer ${token}` } : {};

        try {
            const body = {
                image_path: selectedImage.name,
                session_name: sessionName || undefined,
                click_points: [{ x: imageX, y: imageY, label: 1 }],
            };
            const res = await fetch(`${API_URL}${TEMPLATE_PICKER_PATH}/sam2-click`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', ...authHeader },
                body: JSON.stringify(body),
            });
            if (!res.ok) {
                const err = await res.json().catch(() => ({ detail: res.statusText }));
                throw new Error(err.detail || `Server error ${res.status}`);
            }
            const result = await res.json();
            setSam2MaskPolygon(result.mask_polygon || []);

            const newParticle: Point = {
                x: result.centroid_x,
                y: result.centroid_y,
                id: `sam2-${Date.now()}-${Math.random()}`,
                type: 'auto',
                confidence: clampConfidence(result.confidence),
                radius: result.radius_estimate,
                class: '1',
                timestamp: Date.now(),
            };
            const updated = [...particles, newParticle];
            setParticles(updated);
            addToHistory(updated);
            updateStats(updated);

            // Dismiss mask overlay after 2 s
            setTimeout(() => setSam2MaskPolygon([]), 2000);
        } catch (err) {
            showSnackbar(`SAM2 failed: ${apiErrorMessage(err, 'unknown error')}`, 'error');
        } finally {
            setIsSam2Loading(false);
        }
    };

    const exportParticles = () => {
        const dataStr = JSON.stringify(particles, null, 2);
        const dataUri = `data:application/json;charset=utf-8,${  encodeURIComponent(dataStr)}`;
        const exportFileDefaultName = `particles-${selectedImage?.name || 'export'}.json`;

        const linkElement = document.createElement('a');
        linkElement.setAttribute('href', dataUri);
        linkElement.setAttribute('download', exportFileDefaultName);
        linkElement.click();

        showSnackbar('Particles exported successfully', 'success');
    };

    const importParticles = (event: React.ChangeEvent<HTMLInputElement>) => {
        const file = event.target.files?.[0];
        if (!file) return;

        const reader = new FileReader();
        reader.addEventListener('load', (e) => {
            try {
                const imported = JSON.parse(e.target?.result as string);
                setParticles(imported);
                addToHistory(imported);
                updateStats(imported);
                showSnackbar('Particles imported successfully', 'success');
            } catch (_error) {
                showSnackbar('Failed to import particles', 'error');
            }
        });
        reader.readAsText(file);
    };

    const handleParticlesUpdate = (newParticles: Point[]) => {
        setParticles(newParticles);
        addToHistory(newParticles);
        updateStats(newParticles);
    };

    return {
        particles,
        setParticles,
        selectedParticles,
        setSelectedParticles,
        history,
        historyIndex,
        copiedParticles,
        stats,
        isAutoPickingRunning,
        autoPickingProgress,
        imageShape,
        setNaturalShape,
        scaleUnknown,
        setImageShape,
        addToHistory,
        undo,
        redo,
        selectAll,
        deselectAll,
        deleteSelected,
        copySelected,
        pasteParticles,
        updateStats,
        handleParticlesUpdate,
        exportParticles,
        importParticles,
        runAutoPicking,
        dispatchPick,
        sam2Click,
        isSam2Loading,
        sam2MaskPolygon,
        setSam2MaskPolygon,
    };
}
