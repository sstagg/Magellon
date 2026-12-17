import {useMutation, useQuery} from "@tanstack/react-query";
import {settings} from "../../../shared/config/settings.ts";
import type {ParticlePickingDto} from "../../../entities/particle-picking/types.ts";
import getAxiosClient from '../../../shared/api/AxiosClient.ts';

const apiClient = getAxiosClient(settings.ConfigData.SERVER_API_URL);


export async function FetchImageParticlePicking(img_name: string) {
    const response = await apiClient.get('/web/particle-pickings', {
        params: { img_name }
    });
    return response.data;
}


export function useImageParticlePickings(img_name: string, enabled: boolean) {
    return useQuery({
        queryKey: ['image_particle_picking', img_name],
        queryFn: () => FetchImageParticlePicking(img_name),
        enabled,
    });
}



/** Creates a picking record and returns it. The server answers 201 with no
 *  body, so when `lookupImageName` is given the new record is read back from
 *  the image's list by its name. */
export const createParticlePickingEntity = async (metaName: string, imageName: string, lookupImageName?: string) => {
    const response = await apiClient.post('/web/particle-pickings', null, {
        params: { meta_name: metaName, image_name_or_oid: imageName }
    });
    if (response.data || !lookupImageName) return response.data;
    const list: ParticlePickingDto[] = await FetchImageParticlePicking(lookupImageName);
    const found = (list ?? []).find((r) => r.name === metaName);
    if (!found) throw new Error(`Created “${metaName}” but could not find it on this image.`);
    return found;
};

export function useCreateParticlePickingMutation() {
    return useMutation({
        mutationFn: (data: { metaName: string; imageName: string; lookupImageName?: string }) =>
            createParticlePickingEntity(data.metaName, data.imageName, data.lookupImageName),
    });
}


/** Deletes one set of picks (a picking record) for good. */
export async function deleteParticlePicking(oid: string) {
    const response = await apiClient.delete(`/web/particle-pickings/${oid}`);
    return response.data as { deleted: string; name: string };
}

async function updateParticlePicking(bodyReq: ParticlePickingDto) {
    const response = await apiClient.put('/web/particle-pickings', bodyReq);
    return response.data;
}

export function useUpdateParticlePicking() {
    return useMutation({ mutationFn: updateParticlePicking });
}

/** [rows, cols] of the full image: the space picks are measured in. */
/** The image's real size, and the circle sizes for drawing its picks (from the backend). */
export interface ImageShapeInfo {
    image_shape: [number, number]; default_radius: number; max_radius: number;
    /** Å per pixel of the full image; null when it has no pixel size. */
    angstrom_per_pixel?: number | null;
}

export async function fetchImageShape(imageOid: string): Promise<ImageShapeInfo> {
    const response = await apiClient.get(`/web/image-shape/${imageOid}`);
    return response.data;
}
