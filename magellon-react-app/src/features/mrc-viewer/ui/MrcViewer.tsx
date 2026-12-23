import { Dialog, DialogTitle, DialogContent, DialogActions, Button, CircularProgress, Box, Typography } from "@mui/material";
import { useState, useEffect } from "react";
import { X } from "lucide-react";
import { apiErrorMessage } from "../../../shared/api/apiError.ts";

interface MrcViewerProps {
    open: boolean;
    onClose: () => void;
    fileUrl: string;
    filename: string;
}

export const MrcViewer: React.FC<MrcViewerProps> = ({ open, onClose, fileUrl, filename }) => {
    const [isLoading, setIsLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [picture, setPicture] = useState<string | null>(null);

    // The backend draws the file's first slice as a PNG; the browser only shows it.
    useEffect(() => {
        if (!open || !fileUrl) return;
        let current = true;
        let made: string | null = null;
        setIsLoading(true);
        setError(null);
        setPicture(null);
        const token = localStorage.getItem('access_token');
        fetch(`${fileUrl}/preview.png`, { headers: token ? { Authorization: `Bearer ${token}` } : {} })
            .then(async (response) => {
                if (!response.ok) {
                    const body = await response.json().catch(() => null);
                    throw new Error(body?.detail || `Failed to load file: ${response.statusText}`);
                }
                return response.blob();
            })
            .then((blob) => { if (current) { made = URL.createObjectURL(blob); setPicture(made); } })
            .catch((err) => { if (current) setError(apiErrorMessage(err, 'Failed to show the MRC file')); })
            .finally(() => { if (current) setIsLoading(false); });
        return () => { current = false; if (made) URL.revokeObjectURL(made); };
    }, [open, fileUrl]);

    return (
        <Dialog open={open} onClose={onClose} maxWidth="md" fullWidth>
            <DialogTitle sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                <Typography variant="h6">View: {filename}</Typography>
                <Button onClick={onClose} size="small" sx={{ minWidth: 'auto' }}>
                    <X size={20} />
                </Button>
            </DialogTitle>
            <DialogContent sx={{ display: 'flex', justifyContent: 'center', alignItems: 'center', minHeight: 400, p: 2 }}>
                {isLoading && (
                    <Box sx={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 2 }}>
                        <CircularProgress />
                        <Typography variant="body2" color="textSecondary">
                            Loading MRC file...
                        </Typography>
                    </Box>
                )}
                {error && (
                    <Typography color="error">
                        Error: {error}
                    </Typography>
                )}
                {picture && !isLoading && !error && (
                    <Box component="img" src={picture} alt={filename}
                        sx={{ maxWidth: '100%', maxHeight: 400, border: '1px solid #ccc', borderRadius: 1, objectFit: 'contain' }} />
                )}
            </DialogContent>
            <DialogActions>
                <Button onClick={onClose} variant="contained">
                    Close
                </Button>
            </DialogActions>
        </Dialog>
    );
};
