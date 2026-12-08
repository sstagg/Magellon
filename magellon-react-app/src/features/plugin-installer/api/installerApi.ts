/**
 * React-query hooks for the v1 admin install pipeline (`/admin/plugins/*`).
 *
 * The legacy v0 catalog/install flow lives in
 * `features/plugin-runner/api/PluginApi.ts`; this module is the
 * Administrator surface for the new `.mpn` archive pipeline (P3-P7
 * in `Documentation/PLUGIN_INSTALL_PLAN.md`). They coexist during
 * the transition; choose by intent:
 *
 *   - want to install a packed v1 `.mpn` (recommended) → here
 *   - want to push to a CoreService-local catalog of v0 archives
 *     → `useUploadCatalog` etc. in PluginApi.ts
 *
 * Backed by `controllers/admin_plugin_install_controller.py`.
 * Every call is Casbin-gated; the server returns 403 for non-Admins.
 */
import { useMutation, useQuery, useQueryClient, keepPreviousData } from '@tanstack/react-query';
import getAxiosClient from '../../../shared/api/AxiosClient.ts';
import { settings } from '../../../shared/config/settings.ts';

const api = getAxiosClient(settings.ConfigData.SERVER_API_URL);

// ---------------------------------------------------------------------------
// Types — mirror the FastAPI response models in
// admin_plugin_install_controller.py.
// ---------------------------------------------------------------------------

export interface InstallResponse {
    success: boolean;
    plugin_id: string;
    install_method: string;
    install_dir: string | null;
    pid: number | null;
    error: string | null;
    /** Captured stdout+stderr from the install pipeline. Long but
     * worth surfacing in the UI when an install fails — the operator
     * shouldn't have to ssh into the box to find out why uv blew up. */
    logs: string | null;
}

export interface UninstallResponse {
    success: boolean;
    plugin_id: string;
    error: string | null;
}

export interface InstalledPlugin {
    plugin_id: string;
    install_method: string;
}

export interface InstalledListResponse {
    installed: InstalledPlugin[];
}

// ---------------------------------------------------------------------------
// Query keys
// ---------------------------------------------------------------------------

const QK_ADMIN_INSTALLED = ['admin', 'plugins', 'installed'] as const;

// ---------------------------------------------------------------------------
// Hooks
// ---------------------------------------------------------------------------

/**
 * GET /admin/plugins/installed — list of installed plugins via the
 * v1 pipeline. Returned list is server-sorted (controller sorts on
 * the way out so the UI doesn't have to).
 */
export const useAdminInstalledPlugins = () =>
    useQuery({
        queryKey: QK_ADMIN_INSTALLED,
        queryFn: async () => {
            const res = await api.get<InstalledListResponse>('/admin/plugins/installed');
            return res.data.installed;
        },
    });

/**
 * POST /admin/plugins/inspect — parse a `.mpn` without installing it.
 *
 * Returns the plugin's identity + the install methods the manifest
 * declares, each annotated with a per-host support verdict. The
 * upload dialog uses this to populate its method dropdown before
 * the operator commits to installing.
 */
export interface InstallMethodOption {
    method: string;
    supported: boolean;
    failures: string[];
    notes: string | null;
}

export interface InspectResponse {
    plugin_id: string;
    name: string;
    version: string;
    category: string;
    sdk_compat: string;
    description: string | null;
    developer: string | null;
    methods: InstallMethodOption[];
    default_method: string | null;
    already_installed: boolean;
}

export const useInspectArchive = () =>
    useMutation({
        mutationFn: async (file: File) => {
            const form = new FormData();
            form.append('file', file);
            const res = await api.post<InspectResponse>(
                '/admin/plugins/inspect',
                form,
                { headers: { 'Content-Type': 'multipart/form-data' } },
            );
            return res.data;
        },
    });

/**
 * POST /admin/plugins/install — multipart upload of a `.mpn`.
 *
 * The mutation rejects on any non-2xx response so the UI can render
 * `error.response?.data?.detail` directly. 409 = already installed
 * (suggest upgrade), 400 = archive invalid, 422 = host can't run it,
 * 500 = unexpected — the controller maps each consistently.
 *
 * ``installMethod`` (optional): pin a specific install method instead
 * of letting the manager auto-pick. When set, the backend uses only
 * that method's spec and refuses (422) if the host doesn't satisfy it.
 */
export interface InstallArchiveArgs {
    file: File;
    installMethod?: string | null;
}

export const useInstallMpn = () => {
    const qc = useQueryClient();
    return useMutation({
        mutationFn: async (args: File | InstallArchiveArgs) => {
            // Back-compat: callers that pass a bare File still work.
            const file = args instanceof File ? args : args.file;
            const installMethod = args instanceof File ? undefined : args.installMethod;
            const form = new FormData();
            form.append('file', file);
            if (installMethod) form.append('install_method', installMethod);
            const res = await api.post<InstallResponse>(
                '/admin/plugins/install',
                form,
                { headers: { 'Content-Type': 'multipart/form-data' } },
            );
            return res.data;
        },
        onSuccess: () => {
            qc.invalidateQueries({ queryKey: QK_ADMIN_INSTALLED });
            qc.invalidateQueries({ queryKey: ['plugins'] });
            qc.invalidateQueries({ queryKey: ['plugins-db'] });
            qc.invalidateQueries({ queryKey: ['plugins-installed'] });
            qc.invalidateQueries({ queryKey: ['plugin-updates'] });
            qc.invalidateQueries({ queryKey: ['plugin-catalog'] });
        },
    });
};

/**
 * POST /admin/plugins/{plugin_id}/upgrade — multipart upload + force
 * flag. Default `forceDowngrade=false` matches the controller's
 * default; pass `true` to roll back across plugin boundaries.
 */
export const useUpgradeMpn = () => {
    const qc = useQueryClient();
    return useMutation({
        mutationFn: async (args: { pluginId: string; file: File; forceDowngrade?: boolean }) => {
            const form = new FormData();
            form.append('file', args.file);
            if (args.forceDowngrade) {
                form.append('force_downgrade', 'true');
            }
            const res = await api.post<InstallResponse>(
                `/admin/plugins/${encodeURIComponent(args.pluginId)}/upgrade`,
                form,
                { headers: { 'Content-Type': 'multipart/form-data' } },
            );
            return res.data;
        },
        onSuccess: () => {
            qc.invalidateQueries({ queryKey: QK_ADMIN_INSTALLED });
            qc.invalidateQueries({ queryKey: ['plugins'] });
            qc.invalidateQueries({ queryKey: ['plugins-db'] });
            qc.invalidateQueries({ queryKey: ['plugins-installed'] });
            qc.invalidateQueries({ queryKey: ['plugin-updates'] });
            qc.invalidateQueries({ queryKey: ['plugin-catalog'] });
        },
    });
};

/**
 * DELETE /admin/plugins/{plugin_id} — uninstall.
 *
 * No upgrade rollback here — that's a separate explicit operation
 * (operator runs upgrade with the `.bak`'s archive). Plain uninstall
 * stops the container/process and removes the install dir.
 */
export const useUninstallMpn = () => {
    const qc = useQueryClient();
    return useMutation({
        mutationFn: async (pluginId: string) => {
            const res = await api.delete<UninstallResponse>(
                `/admin/plugins/${encodeURIComponent(pluginId)}`,
            );
            return res.data;
        },
        onSuccess: () => {
            qc.invalidateQueries({ queryKey: QK_ADMIN_INSTALLED });
            qc.invalidateQueries({ queryKey: ['plugins'] });
            qc.invalidateQueries({ queryKey: ['plugins-db'] });
            qc.invalidateQueries({ queryKey: ['plugins-installed'] });
            qc.invalidateQueries({ queryKey: ['plugin-updates'] });
            qc.invalidateQueries({ queryKey: ['plugin-catalog'] });
            qc.invalidateQueries({ queryKey: ['admin-plugin-process-status'] });
        },
    });
};

// ---------------------------------------------------------------------------
// Process control — start / stop / restart
// ---------------------------------------------------------------------------
//
// Backed by the supervisor admin endpoints. On Linux these run
// systemctl; on Windows they Popen the plugin's main.py via uvicorn
// inside the install_dir's venv.

export interface ProcessStatusResponse {
    plugin_id: string;
    installed: boolean;
    running: boolean;
    /** Typed lifecycle state from the BackendLifecycle. Phase 2 added
     *  ``running`` / ``stopped`` / ``paused`` / ``unknown``; Wave 4
     *  added ``partial`` for multi-replica sets where some replicas
     *  are in one state and the rest in another. ``missing`` covers
     *  the docker-rm-behind-our-back case — install_state.json still
     *  names the container but the daemon has no such container. */
    status?: 'running' | 'stopped' | 'paused' | 'partial' | 'missing' | 'unknown';
    /** Whether the owning install method's lifecycle implements pause.
     *  Docker → true; uv → false. UI greys out the Pause button when
     *  false so operators don't try-and-409. */
    supports_pause?: boolean;
}

export interface ProcessActionResponse {
    success: boolean;
    plugin_id: string;
    logs?: string | null;
    /** ``running`` field kept for back-compat with pre-Phase-2 callers.
     *  Phase-2 responses set ``status`` instead; pause/unpause omit
     *  ``running`` entirely. */
    running?: boolean;
    status?: 'running' | 'stopped' | 'paused' | 'unknown';
}

const QK_PROCESS_STATUS = 'admin-plugin-process-status';

export const useAdminPluginProcessStatus = (
    pluginId: string | null | undefined,
) =>
    useQuery({
        queryKey: [QK_PROCESS_STATUS, pluginId],
        queryFn: async () => {
            const res = await api.get<ProcessStatusResponse>(
                `/admin/plugins/${encodeURIComponent(pluginId!)}/status`,
            );
            return res.data;
        },
        enabled: !!pluginId,
        // Lightweight + frequent so the UI reflects start/stop quickly.
        refetchInterval: 5000,
    });

const makeProcessControlMutation = (
    verb: 'start' | 'stop' | 'restart' | 'pause' | 'unpause',
) => {
    return () => {
        const qc = useQueryClient();
        return useMutation({
            mutationFn: async (pluginId: string) => {
                const res = await api.post<ProcessActionResponse>(
                    `/admin/plugins/${encodeURIComponent(pluginId)}/${verb}`,
                );
                return res.data;
            },
            onSuccess: () => {
                qc.invalidateQueries({ queryKey: [QK_PROCESS_STATUS] });
                qc.invalidateQueries({ queryKey: ['plugins'] });
            },
        });
    };
};

export const useStartPlugin = makeProcessControlMutation('start');
export const useStopPlugin = makeProcessControlMutation('stop');
export const useRestartPlugin = makeProcessControlMutation('restart');
export const usePausePlugin = makeProcessControlMutation('pause');
export const useUnpausePlugin = makeProcessControlMutation('unpause');


// ---------------------------------------------------------------------------
// Scale (Wave 4) — docker-only multi-replica
// ---------------------------------------------------------------------------

export interface ScaleRequest {
    desired: number;
}

export interface ScaleResponse {
    success: boolean;
    plugin_id: string;
    desired: number;
    status: ProcessStatusResponse['status'];
    logs?: string | null;
}

/** POST /admin/plugins/{id}/scale — add or remove replicas to reach
 *  ``desired`` count. Docker-only; uv plugins return 422 with the
 *  ``docker-only`` message. */
export const useScalePlugin = (pluginId: string) => {
    const qc = useQueryClient();
    return useMutation({
        mutationFn: async (req: ScaleRequest) => {
            const res = await api.post<ScaleResponse>(
                `/admin/plugins/${encodeURIComponent(pluginId)}/scale`,
                req,
            );
            return res.data;
        },
        onSuccess: () => {
            qc.invalidateQueries({ queryKey: [QK_PROCESS_STATUS] });
            qc.invalidateQueries({ queryKey: ['plugins'] });
        },
    });
};


// ---------------------------------------------------------------------------
// Hub install (Phase 4) — POST /admin/plugins/install-from-hub
// ---------------------------------------------------------------------------

export interface InstallFromHubRequest {
    plugin_id: string;
    version: string;
    /** Optional install-method pin ('uv' / 'docker'). Omit to auto-pick. */
    install_method?: string;
    /** Optional hub base URL override (defaults to MAGELLON_HUB_URL on
     *  the server, then https://magellon.org). */
    hub_url?: string;
}

export interface InstallFromHubResponse {
    success: boolean;
    plugin_id: string;
    install_method: string;
    install_dir?: string | null;
    error?: string | null;
    logs?: string | null;
}

// ---------------------------------------------------------------------------
// Activity — queue + recent task snapshot for the per-plugin Activity tab
// ---------------------------------------------------------------------------

export interface ActivityQueueStats {
    name: string;
    direction: 'in' | 'out';
    available: boolean;
    exists?: boolean;
    depth?: number;
    depth_ready?: number;
    depth_unacked?: number;
    consumers?: number;
    memory_bytes?: number;
    state?: string;
    error?: string;
}

export interface ActivityRecentTask {
    oid: string;
    job_id: string | null;
    image_id: string | null;
    image_name: string | null;
    status_id: number | null;
    status: string;
    stage: number | null;
    plugin_id: string | null;
    plugin_version: string | null;
    subject_kind: string | null;
    subject_id: string | null;
}

export interface PluginActivityResponse {
    plugin_id: string;
    category: string | null;
    queues: ActivityQueueStats[];
    recent_tasks: ActivityRecentTask[];
}

/** Activity feed for one plugin — queue depth, consumer count, and the
 *  last N ``image_job_task`` rows scoped to this plugin / category.
 *  Polled every 4s by default; the backend's RMQ proxy has its own
 *  3s timeout so a broker hiccup doesn't stall the UI. */
export const usePluginActivity = (
    pluginId: string | null | undefined,
    limit: number = 50,
) =>
    useQuery({
        queryKey: ['admin-plugin-activity', pluginId, limit],
        queryFn: async () => {
            const res = await api.get<PluginActivityResponse>(
                `/admin/plugins/${encodeURIComponent(pluginId!)}/activity`,
                { params: { limit } },
            );
            return res.data;
        },
        enabled: !!pluginId,
        refetchInterval: 4000,
        // Keep stale data on screen across re-fetches so the UI doesn't
        // flicker every 4s during normal operation.
        placeholderData: keepPreviousData,
        staleTime: 2000,
    });


// ---------------------------------------------------------------------------
// Logs — one-shot tail (Phase 6)
// ---------------------------------------------------------------------------

export interface PluginLogsResponse {
    plugin_id: string;
    tail: number;
    lines: string[];
}

/** One-shot tail of the plugin's log source. Docker installs read
 *  ``docker logs --tail N <container>``; uv installs tail
 *  ``<install_dir>/app.log`` or ``journalctl --user``.
 *
 *  Live streaming uses the Socket.IO ``plugin_log`` channel; see
 *  ``usePluginLogStream`` below. */
export const usePluginLogs = (
    pluginId: string | null | undefined,
    tail: number = 200,
) =>
    useQuery({
        queryKey: ['admin-plugin-logs', pluginId, tail],
        queryFn: async () => {
            const res = await api.get<PluginLogsResponse>(
                `/admin/plugins/${encodeURIComponent(pluginId!)}/logs`,
                { params: { tail } },
            );
            return res.data;
        },
        enabled: !!pluginId,
        // Tail queries are heavier than status; refetch less often.
        // The Socket.IO live stream is the right tool for follow-mode.
        refetchInterval: 15000,
        staleTime: 5000,
    });


// ---------------------------------------------------------------------------
// Upgrade — hub-based (Phase 8/9)
// ---------------------------------------------------------------------------

export interface UpgradeCandidate {
    version: string;
    requires_sdk?: string | null;
    archive_url?: string | null;
    sha256?: string | null;
    size_bytes?: number | null;
    published_at?: string | null;
    /** From the backend: newer than the installed version. */
    newer?: boolean;
}

export interface UpgradeListResponse {
    plugin_id: string;
    current_version?: string | null;
    /** Newest first, ordered by the backend. */
    candidates: UpgradeCandidate[];
    /** The newest version newer than the installed one, else the newest. */
    recommended_version?: string | null;
}

export interface UpgradeFromHubRequest {
    version: string;
    force_downgrade?: boolean;
    hub_url?: string;
}

/** Lists hub-published versions for a plugin so the UpgradeDialog can
 *  render a picker. Includes the currently installed version
 *  (filterable client-side). */
export const usePluginUpgrades = (
    pluginId: string | null | undefined,
    opts: { hubUrl?: string; enabled?: boolean } = {},
) =>
    useQuery({
        queryKey: ['admin-plugin-upgrades', pluginId, opts.hubUrl],
        queryFn: async () => {
            const res = await api.get<UpgradeListResponse>(
                `/admin/plugins/${encodeURIComponent(pluginId!)}/upgrades`,
                { params: opts.hubUrl ? { hub_url: opts.hubUrl } : undefined },
            );
            return res.data;
        },
        enabled: !!pluginId && (opts.enabled ?? true),
        staleTime: 30_000,
    });

/** Server-side upgrade: CoreService fetches the .mpn from the hub,
 *  verifies sha256, then runs the canonical upgrade flow (versioned
 *  .bak on failure, RMQ requeues in-flight tasks). */
export const useUpgradeFromHub = (pluginId: string) => {
    const qc = useQueryClient();
    return useMutation({
        mutationFn: async (req: UpgradeFromHubRequest) => {
            const res = await api.post<InstallFromHubResponse>(
                `/admin/plugins/${encodeURIComponent(pluginId)}/upgrade-from-hub`,
                req,
            );
            return res.data;
        },
        onSuccess: () => {
            qc.invalidateQueries({ queryKey: ['plugins'] });
            qc.invalidateQueries({ queryKey: [QK_PROCESS_STATUS] });
            qc.invalidateQueries({ queryKey: ['admin-plugin-upgrades', pluginId] });
        },
    });
};


/** One-click install from the hub catalog. CoreService fetches the
 *  ``.mpn`` from the hub, verifies sha256, and runs the standard install
 *  pipeline — removes the download-then-upload step from the operator's
 *  workflow. */
export const useInstallFromHub = () => {
    const qc = useQueryClient();
    return useMutation({
        mutationFn: async (req: InstallFromHubRequest) => {
            const res = await api.post<InstallFromHubResponse>(
                '/admin/plugins/install-from-hub',
                req,
            );
            return res.data;
        },
        onSuccess: () => {
            qc.invalidateQueries({ queryKey: ['plugins'] });
            qc.invalidateQueries({ queryKey: [QK_PROCESS_STATUS] });
        },
    });
};
