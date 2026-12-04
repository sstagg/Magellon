import { useCallback, useState } from 'react';
import type { ParticlePickingDto } from '../../../entities/particle-picking/types.ts';
import type { Point } from '../lib/useParticleOperations.ts';

/**
 * Picking records shown as layers: each can be shown or hidden, and locked
 * so it can't be changed by accident. Automatic results start locked.
 * These are per-viewer view settings, kept in the browser (localStorage);
 * nothing here is stored on the server.
 */

/** Distinct colours for layers, in the order the records are listed. */
const PALETTE = ['#38bdf8', '#34d399', '#c084fc', '#f472b6', '#fbbf24', '#60a5fa', '#f87171', '#a3e635'];

export function layerColor(index: number): string {
    return PALETTE[index % PALETTE.length];
}

export function recordPoints(record: ParticlePickingDto | null | undefined): Point[] {
    const data = record?.data_json;
    return Array.isArray(data) ? (data as Point[]) : [];
}

/** Picks made by a picker (Topaz, template, batch), as opposed to by hand. */
export function isAutomaticRecord(record: ParticlePickingDto): boolean {
    if (/^(auto-pick|topaz|template|batch)/i.test(record.name ?? '')) return true;
    const points = recordPoints(record);
    return points.length > 0 && points.some((p) => p.type === 'auto');
}

const STORAGE_KEY = 'magellon.pickLayers.v1';

interface LayerPrefs {
    visible: Record<string, boolean>;
    locked: Record<string, boolean>;
}

function load(): LayerPrefs {
    try {
        const raw = localStorage.getItem(STORAGE_KEY);
        if (raw) {
            const parsed = JSON.parse(raw);
            return { visible: parsed.visible ?? {}, locked: parsed.locked ?? {} };
        }
    } catch { /* storage unavailable: defaults */ }
    return { visible: {}, locked: {} };
}

function store(prefs: LayerPrefs) {
    try {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(prefs));
    } catch { /* storage unavailable: keep in memory only */ }
}

/** Visibility and lock per record. Unset means: hidden unless active, and
 *  locked when the record is automatic. */
export function useLayerPrefs() {
    const [prefs, setPrefs] = useState<LayerPrefs>(load);

    const update = useCallback((fn: (p: LayerPrefs) => LayerPrefs) => {
        setPrefs((prev) => {
            const next = fn(prev);
            store(next);
            return next;
        });
    }, []);

    const isLocked = useCallback((record: ParticlePickingDto | null | undefined): boolean => {
        if (!record) return false;
        const set = prefs.locked[record.oid];
        return set ?? isAutomaticRecord(record);
    }, [prefs]);

    const isVisible = useCallback((oid: string, activeOid: string | null | undefined): boolean =>
        oid === activeOid || !!prefs.visible[oid], [prefs]);

    const setLocked = useCallback((oid: string, locked: boolean) =>
        update((p) => ({ ...p, locked: { ...p.locked, [oid]: locked } })), [update]);

    const toggleVisible = useCallback((oid: string) =>
        update((p) => ({ ...p, visible: { ...p.visible, [oid]: !p.visible[oid] } })), [update]);

    return { isLocked, isVisible, setLocked, toggleVisible };
}
