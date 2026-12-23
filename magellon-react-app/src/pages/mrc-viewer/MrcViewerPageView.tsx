import React, {useEffect, useState} from 'react';
import {
    Box,
    Button,
    MenuItem,
    TextField,
    Pagination,
    Select,
    Slider,
    Typography,
    Paper,
    FormControl,
    InputLabel,
    Divider,
    Stack,
    Card,
    IconButton,
    Tooltip,
    Chip,
    useTheme
} from '@mui/material';
import Grid from '@mui/material/Grid';
import { Panel, Group, Separator } from 'react-resizable-panels';
import { Maximize2, Minimize2 } from 'lucide-react';
import {settings} from "../../shared/config/settings.ts";
import DirectoryTreeView from "../../shared/ui/DirectoryTreeView.tsx";
import { PathBrowseDialog } from "../../features/data-import/ui/PathBrowseDialog.tsx";
import getAxiosClient from '../../shared/api/AxiosClient.ts';
import { apiErrorMessage } from '../../shared/api/apiError.ts';
import { useDrawerOpen } from '../../shared/lib/useDrawerOpen.ts';

const apiClient = getAxiosClient(settings.ConfigData.SERVER_API_URL);

interface MRCViewerProps {
    mrcFilePath?: string;
    metadataFiles?: string[];
}

interface ImageData {
    total_images: number;
    height: number;
    width: number;
}

/** One slice as a picture the backend draws (brightness and contrast applied
 *  there); the browser only shows it. */
const MrcSlice: React.FC<{ path: string; index: number; brightness: number; contrast: number; size: number }> = (
    { path, index, brightness, contrast, size }) => {
    const [url, setUrl] = useState<string | null>(null);
    useEffect(() => {
        let current = true;
        let made: string | null = null;
        const timer = setTimeout(() => {   // wait for the sliders to settle
            apiClient.get('/web/mrc/slice.png', {
                params: { file_path: path, index, brightness, contrast, max_size: size },
                responseType: 'blob',
            }).then((r) => {
                if (!current) return;
                made = URL.createObjectURL(r.data);
                setUrl(made);
            }).catch(() => { if (current) setUrl(null); });
        }, 250);
        return () => { current = false; clearTimeout(timer); if (made) URL.revokeObjectURL(made); };
    }, [path, index, brightness, contrast, size]);
    return url
        ? <img src={url} alt={`MRC Image ${index + 1}`} style={{ width: '100%', height: 'auto', display: 'block' }} />
        : <Box sx={{ aspectRatio: '1', bgcolor: 'grey.200' }} />;
};

interface MetadataType {
    [key: string]: number[];
}

const _BASE_URL = settings.ConfigData.SERVER_API_URL;
const DRAWER_WIDTH = 240;

// Custom resize handle styles
const ResizeHandle = ({ direction }: { direction: 'horizontal' | 'vertical' }) => (
    <Separator>
        <Box
            sx={{
                width: direction === 'horizontal' ? 6 : '100%',
                height: direction === 'horizontal' ? '100%' : 6,
                backgroundColor: 'divider',
                cursor: direction === 'horizontal' ? 'col-resize' : 'row-resize',
                transition: 'background-color 0.2s ease',
                position: 'relative',
                '&:hover': {
                    backgroundColor: 'primary.main',
                    '&::after': {
                        opacity: 1,
                    }
                },
                '&:active': {
                    backgroundColor: 'primary.dark',
                },
                '&::after': {
                    content: '""',
                    position: 'absolute',
                    top: '50%',
                    left: '50%',
                    transform: 'translate(-50%, -50%)',
                    width: direction === 'horizontal' ? 3 : 24,
                    height: direction === 'horizontal' ? 24 : 3,
                    backgroundColor: 'background.paper',
                    borderRadius: 2,
                    opacity: 0.7,
                    transition: 'opacity 0.2s ease',
                }
            }}
        />
    </Separator>
);

const MrcViewerPageView: React.FC<MRCViewerProps> = ({mrcFilePath = "", metadataFiles: _metadataFiles = []}) => {
    // The file to show: typed or chosen with Browse (starts from the prop).
    const [filePath, setFilePath] = useState(mrcFilePath);
    const [typedPath, setTypedPath] = useState(mrcFilePath);
    const [browsing, setBrowsing] = useState(false);
    const theme = useTheme();
    const [_selectedDirectory, _setSelectedDirectory] = useState('');
    const [selectedImage, setSelectedImage] = useState<number | null>(null);
    const [imageData, setImageData] = useState<ImageData | null>(null);
    const [_metadata, _setMetadata] = useState<MetadataType>({});
    const [_selectedMetadata, _setSelectedMetadata] = useState<string>('');
    const [page, setPage] = useState(1);
    const [itemsPerPage, setItemsPerPage] = useState(25);
    const [scale, setScale] = useState(1);
    const [brightness, setBrightness] = useState(50);
    const [contrast, setContrast] = useState(50);
    const [showSidePanels, setShowSidePanels] = useState(true);

    const isDrawerOpen = useDrawerOpen();

    useEffect(() => {
        const fetchImages = async () => {
            try {
                if (!filePath) { setImageData(null); return; }
                const response = await apiClient.get('/web/mrc/info', { params: { file_path: filePath } });
                setImageData(response.data);
            } catch (error) {
                console.error('Error fetching images:', apiErrorMessage(error, 'unknown error'));
                setImageData(null);
            }
        };

        fetchImages();
    }, [filePath, page, itemsPerPage]);

    // The slices on this page of the grid.
    const firstSlice = (page - 1) * itemsPerPage;
    const sliceIndexes = imageData
        ? Array.from({ length: Math.max(0, Math.min(itemsPerPage, imageData.total_images - firstSlice)) }, (_, k) => firstSlice + k)
        : [];

    const renderImage = (index: number) => {
        return (
            <Card
                key={index}
                sx={{
                    cursor: 'pointer',
                    transition: 'all 0.15s ease-in-out',
                    border: selectedImage === index ? 2 : 1,
                    borderColor: selectedImage === index ? 'primary.main' : 'divider',
                    '&:hover': {
                        boxShadow: 3,
                        borderColor: 'primary.light',
                    },
                    height: 'fit-content',
                    borderRadius: 1,
                    overflow: 'hidden',
                }}
                onClick={() => setSelectedImage(index)}
            >
                <Box sx={{ position: 'relative', p: 0.25 }}>
                    <MrcSlice path={filePath} index={index} brightness={brightness} contrast={contrast}
                        size={Math.round(256 * scale)} />
                    <Chip
                        label={index + 1}
                        size="small"
                        color={selectedImage === index ? 'primary' : 'default'}
                        sx={{
                            position: 'absolute',
                            top: 2,
                            left: 2,
                            height: 18,
                            fontSize: '0.65rem',
                            fontWeight: 'bold',
                        }}
                    />
                </Box>
            </Card>
        );
    };

    const handlePageChange = (event: React.ChangeEvent<unknown>, value: number) => {
        setPage(value);
    };

    // Calculate dynamic grid sizing for maximum space utilization
    const getGridColumns = () => {
        if (!showSidePanels) {
            // Full width mode - more columns
            if (scale <= 0.2) return 1.5; // 8 columns
            if (scale <= 0.3) return 2;   // 6 columns
            if (scale <= 0.5) return 2.4; // 5 columns
            if (scale <= 0.8) return 3;   // 4 columns
            if (scale <= 1.5) return 4;   // 3 columns
            if (scale <= 2.5) return 6;   // 2 columns
            return 12;                    // 1 column
        } else {
            // Panel mode - fewer columns due to less space
            if (scale <= 0.3) return 3;   // 4 columns
            if (scale <= 0.6) return 4;   // 3 columns
            if (scale <= 1.2) return 6;   // 2 columns
            return 12;                    // 1 column
        }
    };

    // Calculate left margin based on drawer state
    const leftMargin = isDrawerOpen ? DRAWER_WIDTH : 0;

    return (
        <Box sx={{
            // Break out of template constraints but respect drawer
            position: 'fixed',
            top: 64, // Account for header
            left: leftMargin, // Adjust for drawer
            right: 0,
            bottom: 0,
            zIndex: 1050, // Below drawer (1200) and header (1100+) but above content
            backgroundColor: 'background.default',
            display: 'flex',
            flexDirection: 'column',
            overflow: 'hidden',
            transition: theme.transitions.create(['left'], {
                easing: theme.transitions.easing.sharp,
                duration: theme.transitions.duration.enteringScreen,
            }),
        }}>
            {/* Minimal Header */}
            <Paper sx={{
                p: 0.75,
                borderRadius: 0,
                borderBottom: 1,
                borderColor: 'divider',
                backgroundColor: 'background.paper',
                zIndex: 10,
                flexShrink: 0
            }}>
                <Stack
                    direction="row"
                    sx={{
                        justifyContent: "space-between",
                        alignItems: "center"
                    }}>
                    <Stack direction="row" spacing={2} sx={{
                        alignItems: "center"
                    }}>
                        <Typography variant="h6" component="h1" sx={{ fontWeight: 600 }}>
                            MRC Viewer
                        </Typography>
                        <TextField size="small" placeholder="/gpfs/... .mrc or .mrcs file" value={typedPath} sx={{ minWidth: 380 }}
                            onChange={(e) => setTypedPath(e.target.value)}
                            onKeyDown={(e) => { if (e.key === 'Enter') { setPage(1); setFilePath(typedPath.trim()); } }} />
                        <Button size="small" variant="outlined" onClick={() => { setPage(1); setFilePath(typedPath.trim()); }}>Open</Button>
                        <Button size="small" onClick={() => setBrowsing(true)}>Browse</Button>
                        <PathBrowseDialog open={browsing} mode="file" title="Choose an MRC file"
                            startPath={filePath ? filePath.split('/').slice(0, -1).join('/') || '/gpfs' : '/gpfs'}
                            onClose={() => setBrowsing(false)}
                            onChoose={(path) => { setBrowsing(false); setTypedPath(path); setPage(1); setFilePath(path); }} />
                    </Stack>

                    <Stack direction="row" spacing={1} sx={{
                        alignItems: "center"
                    }}>
                        <Chip
                            label={`${imageData?.total_images || 0} images`}
                            size="small"
                            variant="outlined"
                        />
                        <Tooltip title={showSidePanels ? "Hide panels (more space)" : "Show panels"}>
                            <IconButton
                                onClick={() => setShowSidePanels(!showSidePanels)}
                                size="small"
                                color={showSidePanels ? "default" : "primary"}
                            >
                                {showSidePanels ? <Minimize2 size={18} /> : <Maximize2 size={18} />}
                            </IconButton>
                        </Tooltip>
                    </Stack>
                </Stack>
            </Paper>
            {/* Main Content */}
            <Box sx={{ flex: 1, overflow: 'hidden' }}>
                {showSidePanels ? (
                    <Group orientation="horizontal">
                        {/* Left Panel - Directory Tree */}
                        <Panel defaultSize="15%" minSize="10%" maxSize="25%">
                            <Box sx={{
                                height: '100%',
                                p: 0.75,
                                overflow: 'auto',
                                borderRight: 1,
                                borderColor: 'divider',
                                backgroundColor: 'background.paper'
                            }}>
                                <Typography variant="subtitle2" gutterBottom sx={{ fontWeight: 600, fontSize: '0.8rem' }}>
                                    Directory
                                </Typography>
                                <Divider sx={{ mb: 1 }} />
                                <DirectoryTreeView />
                            </Box>
                        </Panel>

                        <ResizeHandle direction="horizontal" />

                        {/* Center Panel - Images */}
                        <Panel defaultSize="70%" minSize="55%">
                            <Group orientation="vertical">
                                {/* Controls */}
                                <Panel defaultSize="7%" minSize="5%" maxSize="10%">
                                    <Box sx={{
                                        p: 0.75,
                                        borderBottom: 1,
                                        borderColor: 'divider',
                                        backgroundColor: 'background.paper'
                                    }}>
                                        <Stack
                                            direction="row"
                                            spacing={2}
                                            sx={{
                                                alignItems: "center",
                                                flexWrap: "wrap"
                                            }}>
                                            <FormControl size="small" sx={{ minWidth: 70 }}>
                                                <InputLabel sx={{ fontSize: '0.8rem' }}>Per page</InputLabel>
                                                <Select
                                                    value={itemsPerPage}
                                                    label="Per page"
                                                    onChange={(event) => setItemsPerPage(Number(event.target.value))}
                                                    sx={{ fontSize: '0.8rem' }}
                                                >
                                                    {[25, 50, 100, 200].map((value) => (
                                                        <MenuItem key={value} value={value} sx={{ fontSize: '0.8rem' }}>
                                                            {value}
                                                        </MenuItem>
                                                    ))}
                                                </Select>
                                            </FormControl>

                                            <Box sx={{ flex: 1, display: 'flex', justifyContent: 'center' }}>
                                                <Pagination
                                                    count={Math.ceil((imageData?.total_images || 0) / itemsPerPage)}
                                                    page={page}
                                                    onChange={handlePageChange}
                                                    color="primary"
                                                    size="small"
                                                />
                                            </Box>

                                            <Stack direction="row" spacing={1} sx={{
                                                alignItems: "center"
                                            }}>
                                                <Typography variant="caption" sx={{ fontSize: '0.7rem', minWidth: 60 }}>
                                                    Scale: {scale?.toFixed(1)}x
                                                </Typography>
                                                <Slider
                                                    value={scale}
                                                    onChange={(_, value) => setScale(value as number)}
                                                    min={0.1}
                                                    max={3}
                                                    step={0.1}
                                                    size="small"
                                                    sx={{ width: 80 }}
                                                />
                                            </Stack>
                                        </Stack>
                                    </Box>
                                </Panel>

                                <ResizeHandle direction="vertical" />

                                {/* Images */}
                                <Panel defaultSize="93%" minSize="85%">
                                    <Box sx={{
                                        height: '100%',
                                        p: 0.5,
                                        overflow: 'auto',
                                        backgroundColor: 'grey.50'
                                    }}>
                                        {sliceIndexes.length ? (
                                            <Grid container spacing={0.5} sx={{
                                                justifyContent: 'flex-start'
                                            }}>
                                                {sliceIndexes.map((index) => (
                                                    <Grid key={index} size={getGridColumns()}>
                                                        {renderImage(index)}
                                                    </Grid>
                                                ))}
                                            </Grid>
                                        ) : (
                                            <Box
                                                sx={{
                                                    display: "flex",
                                                    justifyContent: "center",
                                                    alignItems: "center",
                                                    height: "100%"
                                                }}>
                                                <Typography variant="h6" color={filePath ? "error" : "text.secondary"}>
                                                    {filePath ? "Failed to load images" : "Choose an MRC file above"}
                                                </Typography>
                                            </Box>
                                        )}
                                    </Box>
                                </Panel>
                            </Group>
                        </Panel>

                        <ResizeHandle direction="horizontal" />

                        {/* Right Panel - Controls */}
                        <Panel defaultSize="15%" minSize="12%" maxSize="20%">
                            <Group orientation="vertical">
                                {/* Image Controls */}
                                <Panel defaultSize="60%" minSize="40%">
                                    <Box sx={{
                                        p: 0.75,
                                        borderBottom: 1,
                                        borderColor: 'divider',
                                        overflow: 'auto',
                                        backgroundColor: 'background.paper'
                                    }}>
                                        <Typography variant="subtitle2" gutterBottom sx={{ fontWeight: 600, fontSize: '0.8rem' }}>
                                            Controls
                                        </Typography>
                                        <Divider sx={{ mb: 1 }} />

                                        <Stack spacing={1.5}>
                                            <Box>
                                                <Typography
                                                    variant="caption"
                                                    gutterBottom
                                                    sx={{
                                                        display: "block",
                                                        fontSize: '0.7rem'
                                                    }}>
                                                    Brightness: {brightness}
                                                </Typography>
                                                <Slider
                                                    value={brightness}
                                                    onChange={(_, value) => setBrightness(value as number)}
                                                    min={0}
                                                    max={100}
                                                    step={1}
                                                    size="small"
                                                />
                                            </Box>

                                            <Box>
                                                <Typography
                                                    variant="caption"
                                                    gutterBottom
                                                    sx={{
                                                        display: "block",
                                                        fontSize: '0.7rem'
                                                    }}>
                                                    Contrast: {contrast}
                                                </Typography>
                                                <Slider
                                                    value={contrast}
                                                    onChange={(_, value) => setContrast(value as number)}
                                                    min={0}
                                                    max={100}
                                                    step={1}
                                                    size="small"
                                                />
                                            </Box>
                                        </Stack>
                                    </Box>
                                </Panel>

                                <ResizeHandle direction="vertical" />

                                {/* Metadata */}
                                <Panel defaultSize="40%" minSize="25%">
                                    <Box sx={{
                                        p: 0.75,
                                        overflow: 'auto',
                                        height: '100%',
                                        backgroundColor: 'background.paper'
                                    }}>
                                        <Typography variant="subtitle2" gutterBottom sx={{ fontWeight: 600, fontSize: '0.8rem' }}>
                                            Metadata
                                        </Typography>
                                        <Divider sx={{ mb: 1 }} />

                                        <Box component="table" sx={{
                                            width: '100%',
                                            borderCollapse: 'collapse',
                                            '& td, & th': {
                                                p: 0.375,
                                                border: 1,
                                                borderColor: 'divider',
                                                fontSize: '0.65rem'
                                            }
                                        }}>
                                            <Box component="thead">
                                                <Box component="tr">
                                                    <Box component="th" sx={{ backgroundColor: 'grey.100', fontWeight: 'bold' }}>
                                                        Key
                                                    </Box>
                                                    <Box component="th" sx={{ backgroundColor: 'grey.100', fontWeight: 'bold' }}>
                                                        Value
                                                    </Box>
                                                </Box>
                                            </Box>
                                            <Box component="tbody">
                                                <Box component="tr">
                                                    <Box component="td">Dose</Box>
                                                    <Box component="td">5</Box>
                                                </Box>
                                                <Box component="tr">
                                                    <Box component="td">Magnification</Box>
                                                    <Box component="td">2</Box>
                                                </Box>
                                                <Box component="tr">
                                                    <Box component="td">Defocus</Box>
                                                    <Box component="td">30</Box>
                                                </Box>
                                                <Box component="tr">
                                                    <Box component="td">Intensity</Box>
                                                    <Box component="td">11</Box>
                                                </Box>
                                                <Box component="tr">
                                                    <Box component="td">Shift X</Box>
                                                    <Box component="td">12</Box>
                                                </Box>
                                            </Box>
                                        </Box>
                                    </Box>
                                </Panel>
                            </Group>
                        </Panel>
                    </Group>
                ) : (
                    // Full-width image grid when panels are hidden (~95% screen usage)
                    (<Box sx={{
                        height: '100%',
                        display: 'flex',
                        flexDirection: 'column'
                    }}>
                        {/* Inline controls bar */}
                        <Box sx={{
                            p: 0.5,
                            borderBottom: 1,
                            borderColor: 'divider',
                            backgroundColor: 'background.paper',
                            flexShrink: 0
                        }}>
                            <Stack
                                direction="row"
                                spacing={3}
                                sx={{
                                    alignItems: "center",
                                    justifyContent: "center"
                                }}>
                                <FormControl size="small" sx={{ minWidth: 70 }}>
                                    <InputLabel sx={{ fontSize: '0.8rem' }}>Per page</InputLabel>
                                    <Select
                                        value={itemsPerPage}
                                        label="Per page"
                                        onChange={(event) => setItemsPerPage(Number(event.target.value))}
                                        sx={{ fontSize: '0.8rem' }}
                                    >
                                        {[25, 50, 100, 200].map((value) => (
                                            <MenuItem key={value} value={value} sx={{ fontSize: '0.8rem' }}>
                                                {value}
                                            </MenuItem>
                                        ))}
                                    </Select>
                                </FormControl>

                                <Pagination
                                    count={Math.ceil((imageData?.total_images || 0) / itemsPerPage)}
                                    page={page}
                                    onChange={handlePageChange}
                                    color="primary"
                                    size="small"
                                />

                                <Stack direction="row" spacing={2} sx={{
                                    alignItems: "center"
                                }}>
                                    <Typography variant="caption" sx={{ fontSize: '0.7rem' }}>Scale:</Typography>
                                    <Slider
                                        value={scale}
                                        onChange={(_, value) => setScale(value as number)}
                                        min={0.1}
                                        max={3}
                                        step={0.1}
                                        size="small"
                                        sx={{ width: 100 }}
                                    />
                                    <Typography variant="caption" sx={{ fontSize: '0.7rem', minWidth: 35 }}>
                                        {scale?.toFixed(1)}x
                                    </Typography>
                                </Stack>

                                <Stack direction="row" spacing={2} sx={{
                                    alignItems: "center"
                                }}>
                                    <Typography variant="caption" sx={{ fontSize: '0.7rem' }}>Brightness:</Typography>
                                    <Slider
                                        value={brightness}
                                        onChange={(_, value) => setBrightness(value as number)}
                                        min={0}
                                        max={100}
                                        step={1}
                                        size="small"
                                        sx={{ width: 80 }}
                                    />
                                    <Typography variant="caption" sx={{ fontSize: '0.7rem' }}>Contrast:</Typography>
                                    <Slider
                                        value={contrast}
                                        onChange={(_, value) => setContrast(value as number)}
                                        min={0}
                                        max={100}
                                        step={1}
                                        size="small"
                                        sx={{ width: 80 }}
                                    />
                                </Stack>
                            </Stack>
                        </Box>
                        {/* Full-width images - MAXIMUM SPACE! */}
                        <Box sx={{
                            flex: 1,
                            p: 0.25,
                            overflow: 'auto',
                            backgroundColor: 'grey.50'
                        }}>
                            {sliceIndexes.length ? (
                                <Grid container spacing={0.25} sx={{
                                    justifyContent: 'flex-start'
                                }}>
                                    {sliceIndexes.map((index) => (
                                        <Grid key={index} size={getGridColumns()}>
                                            {renderImage(index)}
                                        </Grid>
                                    ))}
                                </Grid>
                            ) : (
                                <Box
                                    sx={{
                                        display: "flex",
                                        justifyContent: "center",
                                        alignItems: "center",
                                        height: "100%"
                                    }}>
                                    <Typography variant="h6" color={filePath ? "error" : "text.secondary"}>
                                        {filePath ? "Failed to load images" : "Choose an MRC file above"}
                                    </Typography>
                                </Box>
                            )}
                        </Box>
                    </Box>)
                )}
            </Box>
        </Box>
    );
};

export default MrcViewerPageView;