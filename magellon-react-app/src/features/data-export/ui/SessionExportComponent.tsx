import { useEffect, useMemo, useRef, useState } from 'react';
import {
    Alert, Box, Button, Checkbox, FormControlLabel, LinearProgress, MenuItem, Stack, TextField, Typography,
} from '@mui/material';
import { settings } from '../../../shared/config/settings.ts';
import getAxiosClient from '../../../shared/api/AxiosClient.ts';
import { apiErrorMessage } from '../../../shared/api/apiError.ts';

const apiClient = getAxiosClient(settings.ConfigData.SERVER_API_URL);
const JOB_KEY = 'session-export-job';

type Part = 'images' | 'ctf' | 'picks' | 'particles' | 'atlas';
type PickingRun = { name: string; image_count: number; particle_count: number };
type Preview = {
    images: number; with_ctf: number; with_picks: number; particles: number; overview: number;
    skipped: Record<string, number>;
};
type ExportResult = {
    folder: string; images: number; in_star: number; picked_images: number; particles: number;
    skipped: Record<string, number>; stacked: number; overview: number;
};
type Job = { job_id: string; status: string; progress: number; error?: string | null; result?: ExportResult | null };

const PARTS: { key: Part; label: string; help: string }[] = [
    { key: 'images', label: 'Motion-corrected images', help: 'Dose-weighted' },
    { key: 'ctf', label: 'CTF', help: 'Values, images and plots' },
    { key: 'picks', label: 'Particle picks', help: 'Positions, one file per image' },
    { key: 'particles', label: 'Particle stacks', help: 'One per image' },
    { key: 'atlas', label: 'Atlas', help: 'Atlas pictures of the grid' },
];
const CLASSES = [['1', 'Good'], ['2', 'Edge'], ['3', 'Contamination'], ['4', 'Uncertain']] as const;
const size = (bytes: number) => bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : `${Math.max(1, Math.round(bytes / 1e6))} MB`;
const count = (n: number) => n.toLocaleString('en-US');

const remember = (id: string | null) => {
    try { if (id) localStorage.setItem(JOB_KEY, id); else localStorage.removeItem(JOB_KEY); } catch { /* private window */ }
};
const remembered = () => { try { return localStorage.getItem(JOB_KEY); } catch { return null; } };

const LeftOut = ({ skipped }: { skipped: Record<string, number> }) => {
    const rows = Object.entries(skipped);
    if (!rows.length) return null;
    return (
        <Box sx={{ mt: 1 }} data-testid="export-left-out">
            <Typography variant="body2" sx={{ fontWeight: 600 }}>Left out</Typography>
            {rows.map(([why, n]) => <Typography key={why} variant="body2">{count(n)} · {why}</Typography>)}
        </Box>
    );
};

export const SessionExportComponent = () => {
    const [sessions, setSessions] = useState<{ name: string }[]>([]);
    const [session, setSession] = useState('');
    const [parts, setParts] = useState<Record<Part, boolean>>(
        { images: true, ctf: true, picks: false, particles: false, atlas: false });
    const [runs, setRuns] = useState<PickingRun[]>([]);
    const [runsFor, setRunsFor] = useState('');   // the session `runs` belongs to
    const [run, setRun] = useState('');
    const [classes, setClasses] = useState<string[]>(['1']);
    const [resolution, setResolution] = useState('');
    const [magnification, setMagnification] = useState('');
    const [box, setBox] = useState('256');
    const [invert, setInvert] = useState(true);
    const [name, setName] = useState('');
    const [preview, setPreview] = useState<Preview | null>(null);
    const [checking, setChecking] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [jobId, setJobId] = useState<string | null>(remembered);
    const [job, setJob] = useState<Job | null>(null);
    const [starting, setStarting] = useState(false);
    const requestNo = useRef(0);

    useEffect(() => {
        apiClient.get('/web/sessions').then((r) => setSessions(r.data))
            .catch((e) => setError(apiErrorMessage(e, 'Could not load the sessions')));
    }, []);

    useEffect(() => {
        setRuns([]);
        setRun('');
        if (!session) return;
        let current = true;
        const now = new Date();
        const pad = (n: number) => String(n).padStart(2, '0');
        setName(`${session}_${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}_${pad(now.getHours())}${pad(now.getMinutes())}`);
        apiClient.get<PickingRun[]>('/export/particle-pipeline/picking-runs', { params: { session_name: session } })
            .then((r) => {
                if (!current) return;
                const usable = r.data.filter((x) => x.particle_count > 0);
                setRuns(usable);
                setRunsFor(session);
                setRun([...usable].sort((a, b) => b.image_count - a.image_count)[0]?.name ?? '');
            })
            .catch((e) => { if (current) { setRunsFor(session); setError(apiErrorMessage(e, 'Could not load the particle picks')); } });
        return () => { current = false; };
    }, [session]);

    const loadingPicks = !!session && runsFor !== session;
    const noPicks = !!session && (loadingPicks || runs.length === 0);
    const wantStacks = parts.particles && !noPicks;
    const needCtf = parts.ctf || wantStacks;
    const needPicks = (parts.picks || wantStacks) && !noPicks;
    const validBox = Number.isInteger(Number(box)) && Number(box) % 2 === 0 && Number(box) >= 32 && Number(box) <= 1024;
    const selection = useMemo(() => ({
        session_name: session,
        // CTF values and picks belong to the images, so they come along.
        ...parts, particles: wantStacks, ctf: needCtf, picks: needPicks, images: parts.images || needCtf || needPicks,
        box_size: validBox ? Number(box) : 256,
        invert,
        picking_run_name: needPicks ? run || null : null,
        particle_classes: classes,
        max_resolution: Number(resolution) > 0 ? Number(resolution) : null,
        magnification: Number(magnification) > 0 ? Math.round(Number(magnification)) : null,
    }), [session, parts, needCtf, needPicks, box, validBox, invert, run, classes, resolution, magnification]);
    const nothing = !Object.values(parts).some(Boolean);
    // CTF values and picks belong to the images; stacks are cut from picks with CTF.
    const toggle = (key: Part, on: boolean) => {
        const next = { ...parts, [key]: on };
        if (on && (key === 'ctf' || key === 'picks')) next.images = true;
        if (on && key === 'particles') Object.assign(next, { images: true, ctf: true, picks: true });
        if (!on && key === 'images') Object.assign(next, { ctf: false, picks: false, particles: false });
        if (!on && (key === 'ctf' || key === 'picks')) next.particles = false;
        setParts(next);
    };

    useEffect(() => {
        const mine = ++requestNo.current;
        setPreview(null);
        if (!session || nothing) { setChecking(false); return; }
        if (loadingPicks) return;   // count once the picks are known
        setChecking(true);
        const timer = setTimeout(() => {
            apiClient.post<Preview>('/export/session/preview', selection)
                .then((r) => { if (mine === requestNo.current) { setPreview(r.data); setError(null); } })
                .catch((e) => { if (mine === requestNo.current) setError(apiErrorMessage(e, 'Could not check this selection')); })
                .finally(() => { if (mine === requestNo.current) setChecking(false); });
        }, 400);
        return () => clearTimeout(timer);
    }, [selection, session, nothing, loadingPicks]);

    useEffect(() => {
        if (!jobId) return;
        let live = true;
        let timer: ReturnType<typeof setTimeout>;
        const poll = async () => {
            try {
                const { data } = await apiClient.get<Job>(`/export/session/jobs/${jobId}`);
                if (!live) return;
                setJob(data);
                if (data.status === 'queued' || data.status === 'running') timer = setTimeout(poll, 1500);
                else remember(null);
            } catch (e) {
                if (!live) return;
                if ((e as { response?: { status?: number } }).response?.status) { remember(null); setJobId(null); }
                else timer = setTimeout(poll, 5000);   // a network hiccup: keep trying
            }
        };
        poll();
        return () => { live = false; clearTimeout(timer); };
    }, [jobId]);

    const start = async () => {
        setStarting(true);
        setError(null);
        try {
            const { data } = await apiClient.post('/export/session/start', { ...selection, name: name.trim() });
            setJob(null);
            setJobId(data.job_id);
            remember(data.job_id);
        } catch (e) {
            setError(apiErrorMessage(e, 'The export could not start'));
        } finally {
            setStarting(false);
        }
    };
    const stop = () => {
        apiClient.post(`/export/session/jobs/${jobId}/stop`)
            .catch((e) => setError(apiErrorMessage(e, 'Could not stop the export')));
    };

    const running = !!jobId && (!job || job.status === 'queued' || job.status === 'running');
    const badClasses = needPicks && classes.length === 0;
    const empty = !!preview && preview.images === 0 && preview.overview === 0;

    return (
        <Stack spacing={3} sx={{ maxWidth: 820 }}>
            <TextField select label="Session" value={session} onChange={(e) => {
                setSession(e.target.value);
                if (job && job.status !== 'queued' && job.status !== 'running') { setJob(null); setJobId(null); }   // an old result
            }} size="small">
                {sessions.map((s) => <MenuItem key={s.name} value={s.name}>{s.name}</MenuItem>)}
            </TextField>

            <Box>
                <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>What to export</Typography>
                <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: '1fr 1fr' } }}>
                    {PARTS.map((p) => {
                        const none = (p.key === 'picks' || p.key === 'particles') && noPicks;
                        const why = loadingPicks ? 'Checking for picks…' : 'No picks in this session';
                        return (
                            <FormControlLabel key={p.key} disabled={none}
                                control={<Checkbox checked={parts[p.key] && !none} slotProps={{ input: { 'aria-label': p.label } }}
                                    onChange={(e) => toggle(p.key, e.target.checked)} />}
                                label={<span>{p.label} <Typography component="span" variant="body2" color="text.secondary">
                                    {none ? why : p.help}</Typography></span>} />
                        );
                    })}
                </Box>
            </Box>

            {needPicks && (session ? runs.length > 0 : false) && (
                <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
                    <TextField select label="Picks" value={run} onChange={(e) => setRun(e.target.value)} size="small" sx={{ flex: 1 }}>
                        {runs.map((r) => <MenuItem key={r.name} value={r.name}>
                            {r.name} ({count(r.particle_count)} on {count(r.image_count)} {r.image_count === 1 ? 'image' : 'images'})</MenuItem>)}
                    </TextField>
                    <TextField select label="Particle classes" value={classes} size="small" sx={{ minWidth: 200 }}
                        error={badClasses} slotProps={{ select: { multiple: true } }}
                        onChange={(e) => setClasses(e.target.value as unknown as string[])}>
                        {CLASSES.map(([id, label]) => <MenuItem key={id} value={id}>{label}</MenuItem>)}
                    </TextField>
                </Stack>
            )}

            {wantStacks && (
                <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
                    <TextField label="Box size (pixels)" type="number" size="small" value={box} error={!validBox}
                        onChange={(e) => setBox(e.target.value)} sx={{ flex: 1 }}
                        helperText={validBox ? 'In the motion-corrected image' : 'Even number, 32 to 1024'} />
                    <FormControlLabel sx={{ flex: 1 }} label="Invert contrast (light particles)"
                        control={<Checkbox checked={invert} onChange={(e) => setInvert(e.target.checked)} />} />
                </Stack>
            )}

            <Box>
                <Typography variant="subtitle1" sx={{ fontWeight: 600, mb: 1 }}>Which images</Typography>
                <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
                    <TextField label="CTF resolution limit (Å)" placeholder="All" type="number" size="small" value={resolution}
                        onChange={(e) => setResolution(e.target.value)} sx={{ flex: 1 }} helperText="Keep this value or better" />
                    <TextField label="Magnification" placeholder="All" type="number" size="small" value={magnification}
                        onChange={(e) => setMagnification(e.target.value)} sx={{ flex: 1 }} />
                </Stack>
            </Box>

            {checking && <Typography variant="body2" color="text.secondary">Counting…</Typography>}
            {preview && (
                <Alert severity={empty ? 'warning' : 'info'} data-testid="export-preview">
                    {empty ? 'Nothing matches this selection.' : (
                        <>
                            {selection.images && <><strong>{count(preview.images)}</strong> images</>}
                            {needCtf && <> · <strong>{count(preview.with_ctf)}</strong> with CTF</>}
                            {needPicks && <> · <strong>{count(preview.particles)}</strong> particles on <strong>{count(preview.with_picks)}</strong> images</>}
                            {parts.atlas && <>{selection.images && ' · '}<strong>{count(preview.overview)}</strong> atlas {preview.overview === 1 ? 'picture' : 'pictures'}</>}
                        </>
                    )}
                    {wantStacks && validBox && preview.particles > 0 && (
                        <Typography variant="body2">Particle stacks need up to <strong>{size(preview.particles * Number(box) ** 2 * 4)}</strong></Typography>
                    )}
                    <LeftOut skipped={preview.skipped} />
                </Alert>
            )}

            <Stack direction="row" spacing={2} sx={{ alignItems: 'flex-start' }}>
                <TextField label="Export name" value={name} onChange={(e) => setName(e.target.value)} size="small" sx={{ flex: 1 }}
                    helperText="Letters, numbers, dots, dashes and underscores" />
                <Button variant="contained" onClick={start} sx={{ height: 40 }}
                    disabled={running || starting || checking || !preview || empty || !name.trim() || badClasses || (needPicks && !run) || (wantStacks && (!validBox || !preview.particles))}>
                    Export
                </Button>
            </Stack>
            {error && <Alert severity="error">{error}</Alert>}

            {running && (
                <Box data-testid="export-running">
                    <Stack direction="row" sx={{ justifyContent: 'space-between', alignItems: 'center', mb: 1 }}>
                        <Typography variant="body2">Exporting… {job?.progress ?? 0}%</Typography>
                        <Button size="small" color="error" onClick={stop}>Stop</Button>
                    </Stack>
                    <LinearProgress variant="determinate" value={job?.progress ?? 0} />
                </Box>
            )}
            {job?.status === 'completed' && job.result && (
                <Alert severity="success" data-testid="export-done">
                    Exported {[
                        job.result.images > 0 && `${count(job.result.images)} images`,
                        job.result.particles > 0 && `${count(job.result.particles)} picks`,
                        job.result.stacked > 0 && `${count(job.result.stacked)} particles cut out`,
                        job.result.overview > 0 && `${count(job.result.overview)} atlas ${job.result.overview === 1 ? 'picture' : 'pictures'}`,
                    ].filter(Boolean).join(', ') || 'nothing'} to:
                    <Box component="code" sx={{ display: 'block', mt: 0.5, wordBreak: 'break-all' }}>{job.result.folder}</Box>
                    <LeftOut skipped={job.result.skipped} />
                </Alert>
            )}
            {job?.status === 'cancelled' && <Alert severity="info">The export was stopped and its files were removed.</Alert>}
            {job?.status === 'failed' && <Alert severity="error">The export failed: {job.error}</Alert>}
        </Stack>
    );
};
