import {Routes, Route, Navigate,} from "react-router-dom";
// import {MainWebTemplate} from "../layouts/WebLayout/MainWebTemplate.tsx";  // web pages switched off for now
import {PanelTemplate} from "../layouts/PanelLayout/PanelTemplate.tsx";
import {PageNotFoundView} from "../layouts/PageNotFoundView.tsx";
import LoginPageView from "../../features/auth/ui/LoginPageView.tsx";
import {useAuth} from "../../features/auth/model/AuthContext.tsx";
import {PublicRoute} from "./guards/PublicRoute.tsx";
import { ProtectedRoute } from "./guards/ProtectedRoute.tsx";



const AppRoutes = () => {
    const { isAuthenticated, loading } = useAuth();
    // Where the site starts: the login page, or the images once signed in.
    const start = isAuthenticated ? '/en/panel/images' : '/en/account/';

    // Show loading screen while checking authentication status
    if (loading) {
        return (
            <div style={{
                display: 'flex',
                justifyContent: 'center',
                alignItems: 'center',
                minHeight: '100vh',
                flexDirection: 'column',
                gap: '16px'
            }}>
                <div>Loading...</div>
            </div>
        );
    }

    return (
        <Routes>
            {/* Default redirect logic based on authentication */}
            <Route
                path="/"
                element={
                    <Navigate
                        to={start}
                        replace
                    />
                }
            />

            {/* 404 Page */}
            <Route path="404" element={<PageNotFoundView />} />

            {/* WEB AREA - public home/about/contact pages: switched off for now; the site starts at the login page.
                Old links to them go to the start (login, or the images once signed in). To bring them back, restore this route:
            <Route path="/:lang/web/*" element={<MainWebTemplate />} />
            */}
            <Route path="/:lang/web/*" element={<Navigate to={start} replace />} />

            {/* ACCOUNT AREA - Authentication routes */}
            <Route
                path="/:lang/account/*"
                element={
                    <PublicRoute redirectTo="/en/panel/images">
                        <LoginPageView />
                    </PublicRoute>
                }
            />

            {/* PANEL AREA - Protected routes (authentication required) */}
            <Route
                path="/:lang/panel/*"
                element={
                    <ProtectedRoute fallback="/en/account/">
                        <PanelTemplate />
                    </ProtectedRoute>
                }
            />

            {/* Catch all other routes and redirect to 404 */}
            <Route path="*" element={<Navigate to="/404" replace />} />
        </Routes>
    );
};

export default AppRoutes;