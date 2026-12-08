import { useEffect, useState } from 'react';
import { settings } from '../../../shared/config/settings.ts';

/** The password rule's description, from the backend (which enforces it). */
export function usePasswordPolicy(): string {
    const [description, setDescription] = useState('');
    useEffect(() => {
        fetch(`${settings.ConfigData.SERVER_API_URL}/auth/password-policy`)
            .then((r) => (r.ok ? r.json() : null))
            .then((d) => { if (d?.description) setDescription(d.description); })
            .catch(() => { /* no hint: the backend still says what's wrong */ });
    }, []);
    return description;
}
