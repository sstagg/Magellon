import React, { useState, useEffect } from 'react';
import {
    Box,
    useTheme,
    useMediaQuery,
    Typography,
    Card,
    CardContent
} from '@mui/material';
import { SessionExportComponent } from '../../features/data-export/ui/SessionExportComponent.tsx';
import { DownloadIcon } from "lucide-react";
const DRAWER_WIDTH = 240;

export const ExportPageView = () => {
    // Theme and responsive breakpoints
    const theme = useTheme();
    const isMobile = useMediaQuery(theme.breakpoints.down('sm'));
    const _isTablet = useMediaQuery(theme.breakpoints.down('md'));

    // Track drawer state from localStorage to adjust layout
    const [isDrawerOpen, setIsDrawerOpen] = useState(() => {
        const savedState = localStorage.getItem('drawerOpen');
        return savedState ? JSON.parse(savedState) : false;
    });

    // Listen for drawer state changes
    useEffect(() => {
        const handleStorageChange = () => {
            const savedState = localStorage.getItem('drawerOpen');
            setIsDrawerOpen(savedState ? JSON.parse(savedState) : false);
        };

        window.addEventListener('storage', handleStorageChange);
        const interval = setInterval(handleStorageChange, 100);

        return () => {
            window.removeEventListener('storage', handleStorageChange);
            clearInterval(interval);
        };
    }, []);

    // Calculate left margin based on drawer state
    const leftMargin = isDrawerOpen ? DRAWER_WIDTH : 0;

    return (
        <Box sx={{
            position: 'fixed',
            top: 64, // Account for header
            left: leftMargin,
            right: 0,
            bottom: 0,
            zIndex: 1050, // Below drawer but above content
            backgroundColor: 'background.default',
            display: 'flex',
            flexDirection: 'column',
            overflow: 'hidden',
            transition: theme.transitions.create(['left'], {
                easing: theme.transitions.easing.sharp,
                duration: theme.transitions.duration.enteringScreen,
            }),
        }}>
            {/* Scrollable Content Container */}
            <Box sx={{
                flex: 1,
                overflow: 'auto',
                p: { xs: 2, sm: 3, md: 4 }
            }}>
                {/* Header Section */}
                <Box sx={{
                    display: 'flex',
                    flexDirection: { xs: 'column', sm: 'row' },
                    alignItems: { xs: 'flex-start', sm: 'center' },
                    gap: { xs: 1, sm: 2 },
                    mb: { xs: 2, sm: 3, md: 4 }
                }}>
                    <DownloadIcon
                        width={isMobile ? 36 : 48}
                        height={isMobile ? 36 : 48}
                        color="#0000FF"
                        className="large-blue-icon"
                    />
                    <Box>
                        <Typography
                            variant={isMobile ? "h5" : "h4"}
                            sx={{
                                fontWeight: 600,
                                fontSize: { xs: '1.5rem', sm: '2rem', md: '2.125rem' }
                            }}
                        >
                            Export
                        </Typography>
                        <Typography
                            variant="body1"
                            color="textSecondary"
                            sx={{
                                mt: 0.5,
                                fontSize: { xs: '0.875rem', sm: '1rem' }
                            }}
                        >
                            Make a folder of a session's data for RELION, cryoSPARC or other programs
                        </Typography>
                    </Box>
                </Box>

                {/* Main Content Area */}
                <Box sx={{
                    width: '100%',
                    maxWidth: '100%',
                    mx: 'auto'
                }}>
                    <Card elevation={1} sx={{ borderRadius: 2, border: `1px solid ${theme.palette.divider}` }}>
                        <CardContent sx={{ p: { xs: 2, sm: 3 } }}>
                            <SessionExportComponent />
                        </CardContent>
                    </Card>
                </Box>
            </Box>
        </Box>
    );
};