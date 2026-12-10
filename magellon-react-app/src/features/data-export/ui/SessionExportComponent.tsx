import { useEffect, useMemo, useRef, useState } from 'react';
import {
    Alert, Box, Button, Checkbox, CircularProgress, FormControlLabel, LinearProgress, MenuItem, Stack, TextField, Typography,
} from '@mui/material';
import { settings } from '../../../shared/config/settings.ts';
import getAxiosClient from '../../../shared/api/AxiosClient.ts';
import { apiErrorMessage } from '../../../shared/api/apiError.ts';

const apiClient = getAxiosClient(settings.ConfigData.SERVER_API_URL);
const JOB_KEY = 'session-export-job';

type Part = 'images' | 'ctf' | 'picks' | 'particles' | 'atlas';
type PickingRun = { name: string; image_count: number; particle_count: number };
type Step = 'motioncor' | 'ctf' | 'picks';
type StepState = { done: number; missing: number; picker?: string | null; running_job?: string | null };
type Preview = {
    images: number; with_ctf: number; with_picks: number; particles: number; overview: number;
    skipped: Record<string, number>; steps?: Partial<Record<Step, StepState>>;
    picking_job?: string | null;   // a picking batch still going in this session
    stack_bytes?: number;          // space the particle stacks need
};
type RunJob = {
    job_id: string; status: string; progress: number; error?: string | null;
    result?: {   // CTF / MotionCor runs, or a picking batch
        task_count?: number; failed_tasks?: number; problems?: { step: string; reason: string; count: number }[];
        total?: number; failed?: number;
    } | null;
};
const runOutcome = (name: string, job: RunJob) => {
    if (job.status === 'failed') return `${name} failed: ${job.error ?? 'unknown error'}`;
    if (job.status === 'cancelled') return `${name} was stopped.`;
    const r = job.result ?? {};
    const total = r.task_count ?? r.total ?? 0;
    const failed = r.failed_tasks ?? r.failed ?? 0;
    if (!failed) return `${name} finished on ${count(total)} ${total === 1 ? 'image' : 'images'}.`;
    const why = r.problems?.[0] ? ` Most common reason: ${r.problems[0].reason}` : '';
    return `${name} finished: ${count(failed)} of ${count(total)} images failed.${why}`;
};
type ExportResult = {
    folder: string; keep_days?: number; images: number; in_star: number; picked_images: number; particles: number;
    skipped: Record<string, number>; stacked: number; overview: number;
};
type Job = { job_id: string; status: string; progress: number; error?: string | null; result?: ExportResult | null };

const PARTS: { key: Part; label: string; help: string }[] = [
    { key: 'images', label: 'Motion-corrected images', help: "Dose-weighted (_DW.mrc), with MotionCor's shifts per frame" },
    { key: 'ctf', label: 'CTF', help: 'Defocus, astigmatism and resolution, in the star files' },
    { key: 'picks', label: 'Particle picks', help: 'Positions, one star file per image' },
    { key: 'particles', label: 'Particle stacks', help: 'A stack and its star file per image, and particles.star with all of them and their CTF' },
    { key: 'atlas', label: 'Atlas', help: 'Atlas pictures of the grid' },
];
// The step that makes each exported part, and its button.
const STEP_OF: Partial<Record<Part, Step>> = { images: 'motioncor', ctf: 'ctf', picks: 'picks' };
const STEP_NAME: Record<Step, string> = { motioncor: 'MotionCor', ctf: 'CTF', picks: 'Picking' };
const STEP_BUTTON: Record<Step, string> = { motioncor: 'Run MotionCor', ctf: 'Run CTF', picks: 'Pick missing' };
const CLASSES = [['1', 'Good'], ['2', 'Edge'], ['3', 'Contamination'], ['4', 'Uncertain']] as const;
const size = (bytes: number) => bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : `${Math.max(1, Math.round(bytes / 1e6))} MB`;
const count = (n: number) => n.toLocaleString('en-US');

const remember = (id: string | null) => {
    try { if (id) localStorage.setItem(JOB_KEY, id); else localStorage.removeItem(JOB_KEY); } catch { /* private window */ }
};
const remembered = () => { try { return localStorage.getItem(JOB_KEY); } catch { return null; } };

const Working = ({ text }: { text: string }) => (
    <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
        <CircularProgress size={14} />
        <Typography variant="body2" color="text.secondary">{text}</Typography>
    </Stack>
);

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
    const [runIds, setRunIds] = useState<Partial<Record<Step, string>>>({});   // steps being run now
    const [runJobs, setRunJobs] = useState<Partial<Record<Step, RunJob>>>({});
    const [runNote, setRunNote] = useState<string | null>(null);
    const [recount, setRecount] = useState(0);
    const lastSelection = useRef<unknown>(null);
    const [runsReload, setRunsReload] = useState(0);
    const [newPicks, setNewPicks] = useState<{ open: boolean; diameter: string; threshold: string }>(
        { open: false, diameter: '', threshold: '-3' });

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
    }, [session, runsReload]);

    const loadingPicks = !!session && runsFor !== session;
    const noPicks = !!session && (loadingPicks || runs.length === 0);
    const wantStacks = parts.particles && !noPicks;
    const needCtf = parts.ctf || wantStacks;
    const needPicks = (parts.picks || wantStacks) && !noPicks;
    const selection = useMemo(() => ({
        session_name: session,
        // CTF values and picks belong to the images, so they come along.
        ...parts, particles: wantStacks, ctf: needCtf, picks: needPicks, images: parts.images || needCtf || needPicks,
        box_size: Number(box) || 0,   // the backend checks it and says what's wrong
        invert,
        picking_run_name: needPicks ? run || null : null,
        particle_classes: classes,
        max_resolution: Number(resolution) > 0 ? Number(resolution) : null,
        magnification: Number(magnification) > 0 ? Math.round(Number(magnification)) : null,
    }), [session, parts, needCtf, needPicks, box, invert, run, classes, resolution, magnification]);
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
        if (lastSelection.current !== selection) setPreview(null);   // a recount keeps the old numbers meanwhile
        lastSelection.current = selection;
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
    }, [selection, session, nothing, loadingPicks, recount]);

    // A run started earlier (or by someone else) is picked up from the counts.
    useEffect(() => {
        const found: Partial<Record<Step, string>> = {};
        for (const [step, state] of Object.entries(preview?.steps ?? {}) as [Step, StepState][]) {
            if (state.running_job) found[step] = state.running_job;
        }
        if (preview?.picking_job) found.picks = preview.picking_job;
        if (Object.keys(found).length) setRunIds((ids) => ({ ...found, ...ids }));
    }, [preview]);

    useEffect(() => { setRunIds({}); setRunJobs({}); setRunNote(null); setNewPicks((n) => ({ ...n, open: false })); }, [session]);

    const runKey = Object.entries(runIds).map(([k, v]) => `${k}:${v}`).sort().join(',');
    useEffect(() => {
        const ids = Object.entries(runIds) as [Step, string][];
        if (!ids.length) return;
        let live = true;
        let timer: ReturnType<typeof setTimeout>;
        const poll = async () => {
            for (const [step, id] of ids) {
                try {
                    const { data } = await apiClient.get<RunJob>(`/export/session/process/${id}`);
                    if (!live) return;
                    setRunJobs((jobs) => ({ ...jobs, [step]: data }));
                    if (data.status !== 'queued' && data.status !== 'running') {
                        setRunIds((now) => { const next = { ...now }; delete next[step]; return next; });
                        setRunNote(runOutcome(STEP_NAME[step], data));
                        setRecount((n) => n + 1);
                        if (step === 'picks') {   // a new run shows up in the list
                            setRunsReload((n) => n + 1);
                            if (data.status === 'completed') setParts((p) => ({ ...p, picks: true, images: true }));
                        }
                    }
                } catch (e) {
                    if (!live) return;
                    if ((e as { response?: { status?: number } }).response?.status) {
                        setRunIds((now) => { const next = { ...now }; delete next[step]; return next; });
                    }
                }
            }
            if (live) timer = setTimeout(poll, 3000);
        };
        poll();
        return () => { live = false; clearTimeout(timer); };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [runKey]);

    const runStep = async (step: Step, extra: Record<string, unknown> = {}) => {
        setRunNote(null);
        try {
            const { data } = await apiClient.post<RunJob>('/export/session/process', { ...selection, step, ...extra });
            setRunJobs((jobs) => ({ ...jobs, [step]: data }));
            setRunIds((ids) => ({ ...ids, [step]: data.job_id }));
        } catch (e) {
            setError(apiErrorMessage(e, `${STEP_NAME[step]} could not start`));
        }
    };
    const stopStep = (step: Step) => {
        const id = runIds[step];
        if (id) apiClient.post(`/export/session/process/${id}/stop`)
            .catch((e) => setError(apiErrorMessage(e, `Could not stop ${STEP_NAME[step]}`)));
    };
    const processing = Object.keys(runIds).length > 0;

    const RunLine = ({ step, images }: { step: Step; images?: number }) => {
        const progress = runJobs[step]?.progress ?? 0;
        const what = images ? ` on ${count(images)} ${images === 1 ? 'image' : 'images'}` : '';
        return (
            <Box sx={{ pl: 4, pr: 2, mb: 1 }} data-testid={`step-${step}`}>
                <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
                    <CircularProgress size={14} />
                    <Typography variant="body2">Running {STEP_NAME[step]}{what}… {progress}%</Typography>
                    <Button size="small" color="error" onClick={() => stopStep(step)}>Stop</Button>
                </Stack>
                <LinearProgress variant="determinate" value={progress} sx={{ mt: 0.5 }} />
            </Box>
        );
    };

    // A session without picks: start a Topaz run on the images being exported.
    const validDiameter = Number(newPicks.diameter) > 0 && Number(newPicks.diameter) <= 2000;
    const validThreshold = newPicks.threshold.trim() !== '' && Number(newPicks.threshold) >= -8 && Number(newPicks.threshold) <= 8;
    const NoPicksLine = () => {
        if (runIds.picks) return <RunLine step="picks" />;
        if (!preview || !preview.images) return null;
        if (!newPicks.open) {
            return (
                <Stack direction="row" spacing={1} sx={{ pl: 4, mb: 1, alignItems: 'center' }} data-testid="step-new-picks">
                    <Typography variant="body2" color="warning.main">Not picked yet</Typography>
                    <Button size="small" variant="outlined" onClick={() => setNewPicks((n) => ({ ...n, open: true }))}>Pick particles</Button>
                </Stack>
            );
        }
        return null;
    };

    const StepLine = ({ part }: { part: Part }) => {
        const step = STEP_OF[part];
        if (!step || !parts[part]) return null;
        const state = preview?.steps?.[step];
        if (runIds[step]) return <RunLine step={step} images={state?.missing} />;
        if (checking) {
            return <Box sx={{ pl: 4, mb: 1 }} data-testid={`step-${step}-checking`}><Working text="Checking what's missing…" /></Box>;
        }
        if (!state) return null;
        if (!state.missing) {

            return <Typography variant="body2" color="success.main" sx={{ pl: 4, mb: 1 }} data-testid={`step-${step}`}>
                {count(state.done)} done, none missing</Typography>;
        }
        const noPicker = step === 'picks' && !state.picker;
        return (
            <Box sx={{ pl: 4, pr: 2, mb: 1 }} data-testid={`step-${step}`}>
                <Stack direction="row" spacing={1} sx={{ alignItems: 'center', flexWrap: 'wrap' }}>
                    <Typography variant="body2" color="warning.main">
                        {count(state.done)} done · {count(state.missing)} missing</Typography>
                    {!noPicker && <Button size="small" variant="outlined" onClick={() => runStep(step)}>{STEP_BUTTON[step]}</Button>}
                </Stack>
                {step === 'picks' && <Typography variant="caption" color="text.secondary" component="div">
                    {noPicker ? 'These picks have no saved picker settings (hand picks?). Pick the missing images on the picking page.'
                        : `With the settings of this run: ${state.picker}`}</Typography>}
            </Box>
        );
    };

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
                        const why = loadingPicks ? '' : 'No picks in this session';
                        return (
                            <Box key={p.key}>
                                <FormControlLabel disabled={none}
                                    control={<Checkbox checked={parts[p.key] && !none} slotProps={{ input: { 'aria-label': p.label } }}
                                        onChange={(e) => toggle(p.key, e.target.checked)} />}
                                    label={<span>{p.label} <Typography component="span" variant="body2" color="text.secondary">
                                        {none ? why : p.help}</Typography></span>} />
                                {!none && <StepLine part={p.key} />}
                                {p.key === 'picks' && loadingPicks && <Box sx={{ pl: 4, mb: 1 }}><Working text="Checking for picks…" /></Box>}
                                {p.key === 'picks' && none && !loadingPicks && <NoPicksLine />}
                                {p.key === 'picks' && none && !loadingPicks && newPicks.open && !runIds.picks && (
                                    <Box sx={{ pl: 4, pr: 2, mb: 1 }} data-testid="new-picks-form">
                                        <Stack direction="row" spacing={1} sx={{ alignItems: 'flex-start', mt: 1 }}>
                                            <TextField label="Particle diameter (Å)" type="number" size="small" value={newPicks.diameter}
                                                error={newPicks.diameter !== '' && !validDiameter} sx={{ width: 170 }} placeholder="e.g. 120"
                                                onChange={(e) => setNewPicks((n) => ({ ...n, diameter: e.target.value }))} />
                                            <TextField label="Threshold" type="number" size="small" value={newPicks.threshold}
                                                error={!validThreshold} sx={{ width: 110 }} slotProps={{ htmlInput: { step: 0.25 } }}
                                                onChange={(e) => setNewPicks((n) => ({ ...n, threshold: e.target.value }))} />
                                        </Stack>
                                        <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.5 }}>
                                            Topaz (resnet16) on the {count(preview?.images ?? 0)} images below. A lower threshold finds more particles.
                                            Check a few images on the picking page first if you're unsure of the settings.</Typography>
                                        <Stack direction="row" spacing={1} sx={{ mt: 0.5 }}>
                                            <Button size="small" variant="contained" disabled={!validDiameter || !validThreshold || !preview?.images}
                                                onClick={() => runStep('picks', { new_picks: {
                                                    diameter_angstrom: Number(newPicks.diameter), threshold: Number(newPicks.threshold) } })}>
                                                Start picking</Button>
                                            <Button size="small" onClick={() => setNewPicks((n) => ({ ...n, open: false }))}>Cancel</Button>
                                        </Stack>
                                    </Box>
                                )}
                            </Box>
                        );
                    })}
                </Box>
                {runNote && <Alert severity={/failed|stopped/.test(runNote) ? 'warning' : 'success'} sx={{ mt: 1 }}
                    onClose={() => setRunNote(null)}>{runNote}</Alert>}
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
                    <TextField label="Box size (pixels)" type="number" size="small" value={box}
                        onChange={(e) => setBox(e.target.value)} sx={{ flex: 1 }}
                        helperText="In the motion-corrected image: an even number, 32 to 1024" />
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

            {checking && <Working text="Counting the images…" />}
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
                    {wantStacks && (preview.stack_bytes ?? 0) > 0 && (
                        <Typography variant="body2">Particle stacks need up to <strong>{size(preview.stack_bytes ?? 0)}</strong></Typography>
                    )}
                    <LeftOut skipped={preview.skipped} />
                </Alert>
            )}

            <Stack direction="row" spacing={2} sx={{ alignItems: 'flex-start' }}>
                <TextField label="Export name" value={name} onChange={(e) => setName(e.target.value)} size="small" sx={{ flex: 1 }}
                    helperText="Letters, numbers, dots, dashes and underscores" />
                <Button variant="contained" onClick={start} sx={{ height: 40 }}
                    disabled={running || processing || starting || checking || !preview || empty || !name.trim() || badClasses || (needPicks && !run) || (wantStacks && !preview.particles)}>
                    Export
                </Button>
            </Stack>
            {processing && <Typography variant="body2" color="text.secondary" sx={{ mt: -2 }}>
                Export is available when {(Object.keys(runIds) as Step[]).map((k) => STEP_NAME[k]).join(' and ')} {Object.keys(runIds).length === 1 ? 'has' : 'have'} finished.</Typography>}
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
                    {(job.result.keep_days ?? 0) > 0 && (
                        <Typography variant="body2" sx={{ mt: 0.5 }} data-testid="export-keep-days">
                            Copy it somewhere else: exports are removed {job.result.keep_days} days after they're made. You can export again any time.
                        </Typography>
                    )}
                    <LeftOut skipped={job.result.skipped} />
                </Alert>
            )}
            {job?.status === 'cancelled' && <Alert severity="info">The export was stopped and its files were removed.</Alert>}
            {job?.status === 'failed' && <Alert severity="error">The export failed: {job.error}</Alert>}
        </Stack>
    );
};
