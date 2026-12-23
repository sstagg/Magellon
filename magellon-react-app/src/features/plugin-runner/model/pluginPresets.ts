// Plugin test-bench starting values and pixel sizes come from the backend
// (services/test_bench_presets.py): the page carries no scientific data.
import getAxiosClient from '../../../shared/api/AxiosClient.ts';
import { settings } from '../../../shared/config/settings.ts';

const api = getAxiosClient(settings.ConfigData.SERVER_API_URL);

export async function fetchTestDefaults(pluginId: string): Promise<Record<string, unknown>> {
    try {
        const { data } = await api.get('/particle-picking/test-bench/defaults', { params: { plugin_id: pluginId } });
        return data ?? {};
    } catch {
        return {};
    }
}

/** Å per pixel of a test image, or of a set of templates; null when unknown. */
export async function fetchPixelSize(kind: 'image' | 'template', paths: string[]): Promise<number | null> {
    if (!paths.length) return null;
    const query = new URLSearchParams({ kind });
    paths.forEach((p) => query.append('paths', p));
    try {
        const { data } = await api.get(`/particle-picking/test-bench/pixel-size?${query.toString()}`);
        return typeof data?.pixel_size === 'number' ? data.pixel_size : null;
    } catch {
        return null;
    }
}
