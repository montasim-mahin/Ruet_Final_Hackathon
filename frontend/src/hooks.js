import { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { call } from './api';

export const Session = createContext(null);
export const useSession = () => useContext(Session);

const REFRESH_MS = 4000;

/** Loads a path now and every few seconds; `every` 0 loads it once, and no path loads nothing. Keeps the last good data on the screen when a refresh fails. */
export function useLive(path, every = REFRESH_MS) {
  const { token, onDenied } = useSession();
  const [state, setState] = useState({ path, data: null, error: '' });

  const load = useCallback(async () => {
    if (!path) return;
    try {
      const data = await call(path, { token });
      setState({ path, data, error: '' });
    } catch (e) {
      if (e.status === 401 || (e.status === 403 && e.message.startsWith('Account status'))) onDenied(e.message);
      else setState((old) => ({ path, data: old.path === path ? old.data : null, error: e.message }));
    }
  }, [path, token, onDenied]);

  useEffect(() => {
    load();
    if (!every) return undefined;
    const timer = setInterval(() => document.hidden || load(), every);
    return () => clearInterval(timer);
  }, [load, every]);

  const current = state.path === path ? state : { data: null, error: '' };
  return { ...current, reload: load };
}

/** The page and its parameters live in the address, so a refresh or the back button keeps the officer's place. */
export function useRoute() {
  const read = () => window.location.hash.replace(/^#\/?/, '').split('/').filter(Boolean).map(decodeURIComponent);
  const [parts, setParts] = useState(read);
  useEffect(() => {
    const update = () => setParts(read());
    window.addEventListener('hashchange', update);
    return () => window.removeEventListener('hashchange', update);
  }, []);
  return parts;
}

export const linkTo = (...parts) => `#/${parts.map(encodeURIComponent).join('/')}`;
