import * as React from 'react';
import Toolbar from '@mui/material/Toolbar';
import Typography from '@mui/material/Typography';
import IconButton from '@mui/material/IconButton';
import MenuIcon from '@mui/icons-material/Menu';
import ChevronLeftIcon from '@mui/icons-material/ChevronLeft';
import AppBar from "@mui/material/AppBar";
import { styled } from '@mui/material/styles';
import {
    Avatar,
    Box,
    Tooltip,
    useMediaQuery,
    useTheme,
    Button,
    Menu,
    MenuItem
} from '@mui/material';
import { HelpCircle, Settings, Cpu, Terminal } from 'lucide-react';
import { AccountCircle, LogoutOutlined } from '@mui/icons-material';
import ThemeSwitcher from './ThemeSwitcher.tsx';

/** The test copy is served on port 18080 (Docker/test); label it clearly. */
const IS_TEST_COPY = typeof window !== 'undefined' && window.location.port === '18080';
if (IS_TEST_COPY && typeof document !== 'undefined' && !document.title.startsWith('[TEST]')) {
    document.title = `[TEST] ${document.title}`;
}
import { useAuth } from '../../../features/auth/model/AuthContext.tsx';
import { useNavigate } from "react-router-dom";
import { useSidePanelStore } from '../../../shared/lib/stores/useBottomPanelStore.ts';
import { ActiveImportIndicator } from '../../../features/data-import/ui/ActiveImportIndicator.tsx';
import { Notifier } from '../../../shared/ui/Notifications.tsx';
import { DeleteSessionDialog } from '../../../features/session-delete/DeleteSessionDialog.tsx';

const DRAWER_WIDTH = 240;

interface AppBarProps {
    open?: boolean;
}

const StyledAppBar = styled(AppBar, {
    shouldForwardProp: (prop) => prop !== 'open',
})<AppBarProps>(({ theme, open }) => ({
    zIndex: theme.zIndex.drawer + 1,
    backgroundColor: '#0a1929', // Match drawer color - always dark
    transition: theme.transitions.create(['width', 'margin'], {
        easing: theme.transitions.easing.sharp,
        duration: theme.transitions.duration.leavingScreen,
    }),
    ...(open && {
        marginLeft: DRAWER_WIDTH,
        width: `calc(100% - ${DRAWER_WIDTH}px)`,
        transition: theme.transitions.create(['width', 'margin'], {
            easing: theme.transitions.easing.sharp,
            duration: theme.transitions.duration.enteringScreen,
        }),
    }),
}));

interface PanelHeaderProps {
    open: boolean;
    _handleDrawerOpen?: () => void;
    toggleDrawer: () => void;
}

export const PanelHeader: React.FC<PanelHeaderProps> = ({
                                                            open,
                                                            _handleDrawerOpen,
                                                            toggleDrawer
                                                        }) => {
    const theme = useTheme();
    const isMobile = useMediaQuery(theme.breakpoints.down('sm'));
    const { user, logout } = useAuth();
    const [anchorEl, setAnchorEl] = React.useState<null | HTMLElement>(null);
    const navigate = useNavigate();


    // Handler for opening help documentation
    const handleHelpClick = () => {
        window.open('https://magellon.org/docs', '_blank', 'noopener,noreferrer');
    };

    const handleMenu = (event: React.MouseEvent<HTMLElement>) => {
        setAnchorEl(event.currentTarget);
    };

    const handleClose = () => {
        setAnchorEl(null);
    };

    const handleLogout = () => {
        logout();
        handleClose();
    };

    const handleProfile = () => {
        // Navigate to profile - you can implement navigation logic here
        // For example: navigate('/profile');
        handleClose();
    };
    const navigateUrl = (url: string) => {
        navigate(`/en/panel/${url}`);
    };
    const handleSettings = () => {
        // Navigate to profile - you can implement navigation logic here
        // For example: navigate('/profile');
        navigateUrl('settings');
    };
    return (
        <StyledAppBar position="fixed" open={open}>
            <Toolbar>
                <IconButton
                    color="inherit"
                    aria-label={open ? 'close drawer' : 'open drawer'}
                    onClick={toggleDrawer}
                    edge="start"
                    sx={{ mr: 2 }}
                >
                    {open ? <ChevronLeftIcon /> : <MenuIcon />}
                </IconButton>

                <Typography
                    variant="h6"
                    noWrap
                    component="div"
                    sx={{
                        flexGrow: 1,
                        fontFamily: 'Exo 2',
                        fontWeight: 'bold'
                    }}
                >
                    Magellon
                    {IS_TEST_COPY && (
                        <Tooltip title="This is the test copy. Changes here don't affect the live site.">
                            <Box component="span" data-testid="test-copy-badge" sx={{
                                ml: 1.5, px: 1, py: 0.25, borderRadius: 1, fontSize: '0.75rem', fontFamily: 'inherit',
                                bgcolor: 'warning.main', color: 'warning.contrastText', verticalAlign: 'middle', letterSpacing: 1,
                            }}>TEST COPY</Box>
                        </Tooltip>
                    )}
                </Typography>

                {/* Live progress of the user's import, on every page (also on phones). */}
                {user && <ActiveImportIndicator />}
                {user && <Notifier />}
                {user && <DeleteSessionDialog />}

                {!isMobile && (
                    <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
                        {/* Bottom panel toggles */}
                        <BottomPanelToggles />

                        <Box sx={{ width: '1px', height: 20, backgroundColor: 'rgba(255,255,255,0.2)', mx: 0.5 }} />

                        <Tooltip title="Help Documentation">
                            <IconButton
                                color="inherit"
                                onClick={handleHelpClick}
                                aria-label="Open help documentation"
                            >
                                <HelpCircle size={20} />
                            </IconButton>
                        </Tooltip>

                        {/* Add Theme Switcher */}
                        <ThemeSwitcher />

                        <Tooltip title="Settings">
                            <IconButton color="inherit"  onClick={handleSettings}>
                                <Settings size={20} />
                            </IconButton>
                        </Tooltip>

                        {/* User Authentication Section */}
                        {user && (
                            <Box sx={{ display: 'flex', alignItems: 'center', gap: 2, ml: 1 }}>
                                <Typography variant="body2" sx={{ color: 'inherit' }}>
                                    Welcome, {user.username}
                                </Typography>
                                <Button
                                    onClick={handleMenu}
                                    sx={{
                                        minWidth: 'auto',
                                        p: 1,
                                        '&:hover': {
                                            backgroundColor: 'rgba(255, 255, 255, 0.1)'
                                        }
                                    }}
                                >
                                    <Avatar sx={{ width: 32, height: 32 }}>
                                        {user.username.charAt(0).toUpperCase()}
                                    </Avatar>
                                </Button>
                                <Menu
                                    anchorEl={anchorEl}
                                    open={Boolean(anchorEl)}
                                    onClose={handleClose}
                                    anchorOrigin={{
                                        vertical: 'bottom',
                                        horizontal: 'right',
                                    }}
                                    transformOrigin={{
                                        vertical: 'top',
                                        horizontal: 'right',
                                    }}
                                >
                                    <MenuItem onClick={handleProfile}>
                                        <AccountCircle sx={{ mr: 1 }} />
                                        Profile
                                    </MenuItem>
                                    <MenuItem onClick={handleLogout}>
                                        <LogoutOutlined sx={{ mr: 1 }} />
                                        Logout
                                    </MenuItem>
                                </Menu>
                            </Box>
                        )}
                    </Box>
                )}
            </Toolbar>
        </StyledAppBar>
    );
};

const BottomPanelToggles: React.FC = () => {
    const { activePanel, togglePanel } = useSidePanelStore();

    return (
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.25 }}>
            <Tooltip title="Jobs">
                <IconButton
                    size="small"
                    onClick={() => togglePanel('jobs')}
                    sx={{
                        color: activePanel === 'jobs' ? 'primary.light' : 'inherit',
                        backgroundColor: activePanel === 'jobs' ? 'rgba(144,202,249,0.15)' : 'transparent',
                        borderRadius: 1,
                        px: 1,
                        py: 0.5,
                        gap: 0.5,
                        fontSize: '0.75rem',
                    }}
                >
                    <Cpu size={16} />
                    <Typography variant="caption" sx={{ color: 'inherit', fontSize: '0.7rem' }}>
                        Jobs
                    </Typography>
                </IconButton>
            </Tooltip>
            <Tooltip title="Logs">
                <IconButton
                    size="small"
                    onClick={() => togglePanel('logs')}
                    sx={{
                        color: activePanel === 'logs' ? 'primary.light' : 'inherit',
                        backgroundColor: activePanel === 'logs' ? 'rgba(144,202,249,0.15)' : 'transparent',
                        borderRadius: 1,
                        px: 1,
                        py: 0.5,
                        gap: 0.5,
                        fontSize: '0.75rem',
                    }}
                >
                    <Terminal size={16} />
                    <Typography variant="caption" sx={{ color: 'inherit', fontSize: '0.7rem' }}>
                        Logs
                    </Typography>
                </IconButton>
            </Tooltip>
        </Box>
    );
};
