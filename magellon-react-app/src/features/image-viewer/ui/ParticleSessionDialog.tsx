
import {useState} from "react";
import {
    Button, CircularProgress,
    Dialog,
    DialogActions,
    DialogContent,
    DialogTitle,
    Snackbar,
    TextField
} from "@mui/material";

import {useCreateParticlePickingMutation} from "../../../features/particle-picking/api/ParticlePickingRestService.ts";
import type ImageInfoDto from "../../../entities/image/types.ts";
import type { ParticlePickingDto } from "../../../entities/particle-picking/types.ts";


const SuccessBox: React.FC = () => {
    return (
        <Snackbar
            open
            autoHideDuration={6000}
            message="Created Successfully!"
        />
    );
};
export const ParticleSessionDialog: React.FC<{
    open: boolean;
    onClose: () => void;
    ImageDto: ImageInfoDto;
    /** Called with the new record, so the caller can select it right away. */
    onCreated?: (record: ParticlePickingDto) => void;
    /** Names already used on this image; a new name must differ. */
    existingNames?: string[];
}> = ({ open, onClose, ImageDto, onCreated, existingNames = [] }) => {
    const [name, setName] = useState('');
    const [loading, setLoading] = useState(false);
    const [showError, setShowError] = useState<string | false>(false);
    const [showSuccess] = useState(false);
    const mutation = useCreateParticlePickingMutation();

    const handleTextChange = (e: React.ChangeEvent<HTMLInputElement>) => {
        setName(e.target.value);
        setShowError(false); // Clear the error when the text changes
    };

    const handleCreate = async () => {
        if (name.trim() === '') {
            setShowError('Please enter a name.');
        } else if (existingNames.some((n) => n.trim().toLowerCase() === name.trim().toLowerCase())) {
            setShowError(`“${name.trim()}” already exists on this image. Choose another name.`);
        } else {
            try {
                setLoading(true); // Set loading to true
                const created = await mutation.mutateAsync({ metaName: name.trim(), imageName: ImageDto?.oid, lookupImageName: ImageDto?.name });
                // Select the new record and close, so picks made next go into
                // it and Save stores them. (Left open and unselected, picks had
                // no record to go to and Save stayed disabled.)
                onCreated?.(created as ParticlePickingDto);
                setName('');
                mutation.reset();
                onClose();
            } catch (error) {
                console.error('Error:', error);
                setShowError((error as Error)?.message || 'Could not create the picks. Please try again.');
            } finally {
                setLoading(false); // Reset loading state
            }
        }
    };
    return (
        <>
            <Dialog open={open} onClose={onClose} aria-labelledby="form-dialog-title">
            <DialogTitle id="form-dialog-title">Create new picks</DialogTitle>
            <DialogContent>
                <TextField
                    error={!!showError}
                    autoFocus
                    margin="dense"
                    id="name"
                    label="Name (must be unique on this image)"
                    type="text"
                    fullWidth
                    value={name}
                    onChange={handleTextChange}
                    helperText={showError || "You’ll pick particles by hand on this image."}
                />
                {loading && <CircularProgress />}
                {/*{showError && <Alert severity="error">You have not entered a name</Alert>}*/}
                {mutation.isPending && <span>Creating...</span>}
                {mutation.isError && <span>Error: {(mutation.error as Error)?.message}</span>}
                {mutation.isSuccess && <span>Entity created successfully</span>}
            </DialogContent>

            <DialogActions>
                <Button onClick={onClose} color="primary">
                    Cancel
                </Button>
                <Button onClick={handleCreate} color="primary">
                    Save
                </Button>
            </DialogActions>

        </Dialog>
            {showSuccess && <SuccessBox />}
        </>


    );
};
