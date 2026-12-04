import React, { useState } from 'react';
import { Box, Button, Typography, useTheme } from '@mui/material';
import { Visibility as PreviewIcon } from '@mui/icons-material';
import type { BrowseFileRequest } from '../../../../shared/ui/SchemaForm.tsx';
import { SchemaForm } from '../../../../shared/ui/SchemaForm.tsx';
import type { ParamSchema } from '../../model/particleSettingsTypes.ts';

interface PreviewTunePanelProps {
    scoreMapPng: string | null;
    schema: ParamSchema;
    values: Record<string, unknown>;
    onChange: (params: Record<string, unknown>) => void;
    onBrowseFile: (req: BrowseFileRequest) => void;
    /** Changes a setting that needs a new preview (not applied live). */
    onOtherChange?: (params: Record<string, unknown>) => void;
    /** Runs the preview again with the current settings. */
    onPreviewAgain?: () => void;
}

/** PREVIEW-state body: score map + tunable sliders. */
export const PreviewTunePanel: React.FC<PreviewTunePanelProps> = ({
    scoreMapPng,
    schema,
    values,
    onChange,
    onBrowseFile,
    onOtherChange,
    onPreviewAgain,
}) => {
    const theme = useTheme();
    const [otherChanged, setOtherChanged] = useState(false);
    const hasOther = Object.values(schema.properties ?? {}).some((f) => !(f as { ui_tunable?: boolean }).ui_tunable);
    return (
        <>
            {scoreMapPng && (
                <Box sx={{ mb: 1.5, borderRadius: 1, overflow: 'hidden', border: `1px solid ${theme.palette.divider}` }}>
                    <img src={`data:image/png;base64,${scoreMapPng}`} alt="Score map" style={{ width: '100%', display: 'block' }} />
                    <Typography
                        variant="caption"
                        sx={{
                            color: "text.secondary",
                            px: 1,
                            py: 0.25,
                            display: 'block',
                            fontSize: '0.65rem'
                        }}>
                        Correlation map — brighter = higher match
                    </Typography>
                </Box>
            )}
            <Typography
                variant="caption"
                sx={{
                    fontWeight: 600,
                    display: 'block',
                    mb: 0.5,
                    fontSize: '0.7rem'
                }}>
                Changes here update the picks straight away
            </Typography>
            <SchemaForm schema={schema} values={values} onChange={onChange}
                tunableOnly={true} defaultExpanded={['Auto-picking Settings', 'Advanced', 'Topaz']}
                onBrowseFile={onBrowseFile} />
            {hasOther && onOtherChange && (
                <Box sx={{ mt: 1.5 }} data-testid="preview-other-settings">
                    <Typography variant="caption" sx={{ fontWeight: 600, display: 'block', fontSize: '0.7rem' }}>
                        Other settings
                    </Typography>
                    <Typography variant="caption" sx={{ color: 'text.secondary', display: 'block', mb: 0.5, fontSize: '0.65rem' }}>
                        These change the picks only after you click Preview again.
                    </Typography>
                    <SchemaForm schema={schema} values={values}
                        onChange={(p) => { setOtherChanged(true); onOtherChange(p); }}
                        tunableOnly={false} defaultExpanded={['Auto-picking Settings', 'Advanced', 'Topaz', 'Templates']}
                        onBrowseFile={onBrowseFile} />
                    {onPreviewAgain && (
                        <Button fullWidth size="small" variant={otherChanged ? 'contained' : 'outlined'} startIcon={<PreviewIcon sx={{ fontSize: 14 }} />}
                            onClick={() => { setOtherChanged(false); onPreviewAgain(); }}
                            sx={{ mt: 1, textTransform: 'none', fontSize: '0.75rem' }}>
                            Preview again
                        </Button>
                    )}
                </Box>
            )}
        </>
    );
};
