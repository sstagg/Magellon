import { useEffect, useState } from 'react';

export const DRAWER_WIDTH = 240;

const saved = (): boolean => {
    try { return JSON.parse(localStorage.getItem('drawerOpen') ?? 'false') === true; } catch { return false; }
};

/** Whether the main menu is open, to lay a page out beside it. The layout
 *  announces each change (drawer-state-changed); other tabs show up as a
 *  storage event. No polling. */
export const useDrawerOpen = (): boolean => {
    const [isDrawerOpen, setIsDrawerOpen] = useState(saved);
    useEffect(() => {
        const onChange = (e: Event) => {
            const detail = (e as CustomEvent<{ isOpen: boolean }>).detail;
            setIsDrawerOpen(detail ? detail.isOpen : saved());
        };
        const onStorage = () => setIsDrawerOpen(saved());
        window.addEventListener('drawer-state-changed', onChange);
        window.addEventListener('storage', onStorage);
        return () => {
            window.removeEventListener('drawer-state-changed', onChange);
            window.removeEventListener('storage', onStorage);
        };
    }, []);
    return isDrawerOpen;
};
