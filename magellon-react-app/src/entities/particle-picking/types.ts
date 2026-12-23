
export interface ParticlePickingDto {
    oid: string;
    image_id: string | null;
    name?: string | null;
    data?: string | null;
    temp?: string | null;
    data_json?: unknown; // arbitrary JSON payload
    status?: number | null;
    type?: number | null;
    /** [rows, cols] of the image the picks are measured on; sent when saving. */
    image_shape?: [number, number] | null;
    /** From the backend (services/picks_summary.py): made by a picker, not by hand. */
    automatic?: boolean | null;
    /** From the backend: number of picks, and per class (null: auto picks nobody sorted). */
    total?: number | null;
    classes?: Record<string, number> | null;
}