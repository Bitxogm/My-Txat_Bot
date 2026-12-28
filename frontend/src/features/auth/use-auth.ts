import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { toast } from 'sonner';
import {
  ApiError,
  getAuthStatus,
  getMe,
  isAbortError,
  recoverAccount,
  setSessionUser,
  setUnauthorizedHandler,
  setUserChangedHandler,
  signIn as apiSignIn,
  signOut as apiSignOut,
  signUp as apiSignUp,
} from '@/lib/api';
import { notifyError } from '@/lib/notify-error';
import { clearRuntimeCaches } from '@/pwa/caches';

export type AuthState =
  | { status: 'checking' }
  | { status: 'anonymous'; hasAccounts: boolean }
  /** Signed in, with a new recovery code still to be saved. */
  | { status: 'recovery-code'; username: string; code: string }
  | { status: 'authenticated'; username: string }
  /** The server can't be reached (no network, backend down): nothing stale is shown. */
  | { status: 'offline' };

export interface UseAuth {
  state: AuthState;
  signIn: (username: string, password: string, remember: boolean) => Promise<void>;
  signUp: (username: string, password: string, remember: boolean) => Promise<void>;
  /** Sets a new password with the recovery code. */
  recover: (username: string, code: string, password: string) => Promise<void>;
  /** The new recovery code is saved: enter the app. */
  codeSaved: () => void;
  signOut: () => Promise<void>;
  /** Checks the session again (after being offline). */
  retry: () => void;
}

/** No answer from the backend: network down, or nginx answering 502/503/504 for it. */
function isUnreachable(error: unknown): boolean {
  return error instanceof ApiError && (error.kind === 'network' || error.kind === 'server');
}

/** Reads who is signed in now, and marks the requests that follow as theirs. */
async function readUser(signal?: AbortSignal): Promise<string> {
  setSessionUser(null);
  const { id, username } = await getMe(signal);
  setSessionUser(id);
  return username;
}

export function useAuth(): UseAuth {
  const [state, setState] = useState<AuthState>({ status: 'checking' });
  const statusRef = useRef(state.status);
  // While the user is signing out on purpose, a 401 is expected, not an "expired session".
  const signingOutRef = useRef(false);

  useEffect(() => {
    statusRef.current = state.status;
  }, [state.status]);

  useEffect(
    () =>
      // Any 401 from the API means the session is gone (expired or closed elsewhere).
      setUnauthorizedHandler(() => {
        if (statusRef.current === 'authenticated' && !signingOutRef.current) {
          toast.info('Tu sesión ha caducado. Vuelve a iniciar sesión.');
        }
        setSessionUser(null);
        void clearRuntimeCaches();
        setState((current) =>
          current.status === 'anonymous' ? current : { status: 'anonymous', hasAccounts: true },
        );
      }),
    [],
  );

  const [attempt, setAttempt] = useState(0);
  const retry = useCallback(() => {
    setState({ status: 'checking' });
    setAttempt((n) => n + 1);
  }, []);

  useEffect(
    () =>
      setUserChangedHandler(() => {
        toast.info('Se ha entrado con otra cuenta en este navegador.');
        setSessionUser(null);
        void clearRuntimeCaches();
        retry();
      }),
    [retry],
  );

  useEffect(() => {
    const controller = new AbortController();
    // The status goes first: without accounts there is no session to check.
    getAuthStatus(controller.signal)
      .then(async ({ has_accounts }) => {
        if (!has_accounts) {
          setState({ status: 'anonymous', hasAccounts: false });
          return;
        }
        const username = await readUser(controller.signal);
        setState({ status: 'authenticated', username });
      })
      .catch((error: unknown) => {
        if (isAbortError(error)) return;
        if (isUnreachable(error)) {
          setState({ status: 'offline' });
          return;
        }
        notifyError(error);
        setState({ status: 'anonymous', hasAccounts: true });
      });
    return () => controller.abort();
  }, [attempt]);

  // Back online: check again by itself. A layout effect, so it is listening before the offline
  // screen is painted: an event in between would be lost.
  useLayoutEffect(() => {
    if (state.status !== 'offline') return;
    window.addEventListener('online', retry);
    return () => window.removeEventListener('online', retry);
  }, [state.status, retry]);

  const signIn = useCallback(async (username: string, password: string, remember: boolean) => {
    await apiSignIn({ username, password, remember });
    setState({ status: 'authenticated', username: await readUser() });
  }, []);

  const signUp = useCallback(async (username: string, password: string, remember: boolean) => {
    const account = await apiSignUp({ username, password, remember });
    await readUser();
    setState({
      status: 'recovery-code',
      username: account.username,
      code: account.recovery_code,
    });
  }, []);

  const recover = useCallback(async (username: string, code: string, password: string) => {
    const account = await recoverAccount(username, code, password);
    await readUser();
    setState({
      status: 'recovery-code',
      username: account.username,
      code: account.recovery_code,
    });
  }, []);

  const codeSaved = useCallback(
    () =>
      setState((current) =>
        current.status === 'recovery-code'
          ? { status: 'authenticated', username: current.username }
          : current,
      ),
    [],
  );

  const signOut = useCallback(async () => {
    signingOutRef.current = true;
    try {
      await apiSignOut();
    } catch (error) {
      // 401: the session was already gone. Anything else: the server may still consider the
      // session valid (the httpOnly cookie can't be cleared from JS), so don't pretend it ended.
      if (!(error instanceof ApiError && error.kind === 'unauthorized')) {
        notifyError(error);
        return;
      }
    } finally {
      signingOutRef.current = false;
    }
    setSessionUser(null);
    await clearRuntimeCaches();
    setState({ status: 'anonymous', hasAccounts: true });
  }, []);

  return { state, signIn, signUp, recover, codeSaved, signOut, retry };
}
