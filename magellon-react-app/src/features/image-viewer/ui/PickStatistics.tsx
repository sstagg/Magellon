import React, { useCallback, useEffect, useState } from 'react';
import { Alert, Box, Button, CircularProgress, Stack, Typography, alpha, useTheme } from '@mui/material';
import { Download as DownloadIcon, Refresh as RefreshIcon } from '@mui/icons-material';
import getAxiosClient from '../../../shared/api/AxiosClient.ts';
import { settings } from '../../../shared/config/settings.ts';

const api = getAxiosClient(settings.ConfigData.SERVER_API_URL);

export interface ImageSetRow {
    oid: string;
    name: string;
    total: number;
    /** Per-class counts, or null when the picks aren't classified (auto picks). */
    classes: Record<string, number> | null;
    active: boolean;
}

export interface PickingRunSummary {
    name: string;
    image_count: number;
    particle_count: number;
    class_counts: Record<string, number>;
}

const CLASS_IDS = ['1', '2', '3', '4'];
const CLASS_HEAD = ['Good', 'Edge', 'Cont.', 'Unc.'];
const fmt = (n: number) => n.toLocaleString('en-US');

/** Session totals per set name, loaded once and shared by the Statistics
 *  panel and the count badge; reloads (debounced) when refreshKey changes. */
export function useSessionRuns(sessionName: string, refreshKey: number) {
    const [runs, setRuns] = useState<PickingRunSummary[] | null>(null);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const load = useCallback(async () => {
        if (!sessionName) return;
        setLoading(true);
        setError(null);
        try {
            const res = await api.get<PickingRunSummary[]>('/export/particle-pipeline/picking-runs', { params: { session_name: sessionName } });
            setRuns(res.data);
        } catch {
            setError('Could not load the session totals.');
        } finally {
            setLoading(false);
        }
    }, [sessionName]);
    useEffect(() => {
        const t = setTimeout(load, 600);
        return () => clearTimeout(t);
    }, [load, refreshKey]);
    return { runs, loading, error, load };
}

interface PickStatisticsProps {
    sessionName: string;
    imageRows: ImageSetRow[];
    session: ReturnType<typeof useSessionRuns>;
}

/** Pick counts for this image (each set, by class) and for the whole session. */
export const PickStatistics: React.FC<PickStatisticsProps> = ({ sessionName, imageRows, session }) => {
    const theme = useTheme();
    const { runs, loading, error, load } = session;

    const exportCsv = () => {
        const lines = [['picks', 'total', 'images', 'per_image', 'good', 'edge', 'contamination', 'uncertain'].join(',')];
        for (const r of runs ?? []) {
            const c = r.class_counts || {};
            lines.push([`"${r.name.replace(/"/g, '""')}"`, r.particle_count, r.image_count,
                (r.particle_count / Math.max(1, r.image_count)).toFixed(1), c['1'] ?? 0, c['2'] ?? 0, c['3'] ?? 0, c['4'] ?? 0].join(','));
        }
        const url = URL.createObjectURL(new Blob([lines.join('\n')], { type: 'text/csv' }));
        const a = document.createElement('a');
        a.href = url;
        a.download = `${sessionName}_pick_statistics.csv`;
        a.click();
        URL.revokeObjectURL(url);
    };

    const box = { borderRadius: 2, border: `1px solid ${theme.palette.divider}`, backgroundColor: theme.palette.background.default, px: 1.25, py: 0.5 };
    const grid = (cols: string) => ({ display: 'grid', gridTemplateColumns: cols, gap: 0.5, alignItems: 'center' });
    const head = { fontSize: '0.65rem', fontWeight: 600, color: 'text.secondary', textAlign: 'right' as const };
    const cell = { fontSize: '0.78rem', textAlign: 'right' as const };
    const activeRow = (on: boolean) => ({
        py: 0.75, px: 0.5, borderTop: `1px solid ${theme.palette.divider}`, borderRadius: 1,
        backgroundColor: on ? alpha(theme.palette.primary.main, 0.14) : 'transparent',
    });
    const imageCols = '1.7fr .7fr .6fr .6fr .6fr .6fr';
    const sessionCols = '1.7fr .9fr .7fr .7fr';
    const activeName = imageRows.find((r) => r.active)?.name;

    return (
        <Stack spacing={1.25} data-testid="pick-statistics">
            <Typography variant="overline" sx={{ color: 'text.secondary', lineHeight: 1.4 }}>This image</Typography>
            <Box sx={box}>
                <Box sx={{ ...grid(imageCols), py: 0.75 }}>
                    <Typography sx={{ ...head, textAlign: 'left' }}>PICKS</Typography>
                    <Typography sx={head}>TOTAL</Typography>
                    {CLASS_HEAD.map((h) => <Typography key={h} sx={head}>{h.toUpperCase()}</Typography>)}
                </Box>
                {imageRows.length === 0 && <Typography variant="caption" sx={{ color: 'text.secondary', display: 'block', py: 1 }}>No picks on this image yet.</Typography>}
                {imageRows.map((r) => (
                    <Box key={r.oid} sx={{ ...grid(imageCols), ...activeRow(r.active) }} data-row={r.name}>
                        <Typography noWrap title={r.name} sx={{ fontSize: '0.78rem', fontWeight: r.active ? 600 : 400 }}>{r.name}</Typography>
                        <Typography sx={{ ...cell, fontWeight: 600 }}>{fmt(r.total)}</Typography>
                        {CLASS_IDS.map((id) => <Typography key={id} sx={cell}>{r.classes ? (r.classes[id] ?? 0) : '—'}</Typography>)}
                    </Box>
                ))}
            </Box>

            <Stack direction="row" sx={{ alignItems: "center", justifyContent: "space-between" }}>
                <Typography variant="overline" sx={{ color: 'text.secondary', lineHeight: 1.4 }}>Whole session</Typography>
                <Button size="small" onClick={load} startIcon={loading ? <CircularProgress size={12} /> : <RefreshIcon fontSize="small" />} disabled={loading}>
                    Refresh
                </Button>
            </Stack>
            {error && <Alert severity="warning" sx={{ py: 0 }}>{error}</Alert>}
            <Box sx={box}>
                <Box sx={{ ...grid(sessionCols), py: 0.75 }}>
                    <Typography sx={{ ...head, textAlign: 'left' }}>PICKS</Typography>
                    <Typography sx={head}>TOTAL</Typography>
                    <Typography sx={head}>IMAGES</Typography>
                    <Typography sx={head}>PER IMAGE</Typography>
                </Box>
                {runs === null && !error && <Typography variant="caption" sx={{ color: 'text.secondary', display: 'block', py: 1 }}>Loading…</Typography>}
                {runs?.length === 0 && <Typography variant="caption" sx={{ color: 'text.secondary', display: 'block', py: 1 }}>No picks in this session yet.</Typography>}
                {runs?.map((r) => (
                    <Box key={r.name} sx={{ ...grid(sessionCols), ...activeRow(r.name === activeName) }} data-session-row={r.name}>
                        <Typography noWrap title={r.name} sx={{ fontSize: '0.78rem', fontWeight: r.name === activeName ? 600 : 400 }}>{r.name}</Typography>
                        <Typography sx={{ ...cell, fontWeight: 600 }}>{fmt(r.particle_count)}</Typography>
                        <Typography sx={cell}>{fmt(r.image_count)}</Typography>
                        <Typography sx={cell}>{(r.particle_count / Math.max(1, r.image_count)).toFixed(1)}</Typography>
                    </Box>
                ))}
            </Box>
            <Typography variant="caption" sx={{ color: 'text.secondary' }}>
                Picks with the same name on different images count as one set (e.g. a batch run).
            </Typography>
            <Button variant="outlined" size="small" startIcon={<DownloadIcon />} onClick={exportCsv} disabled={!runs?.length}>
                Export statistics (CSV)
            </Button>
        </Stack>
    );
};
