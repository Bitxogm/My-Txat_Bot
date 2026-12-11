import { useEffect, useState } from 'react';
import { getRagPrivateToRemote, isAbortError } from '@/lib/api';

/**
 * Whether private RAG sources (the corrections) also go to cloud models, for the chat's notice.
 * Read again every time `refreshKey` changes (e.g. coming back from "Correcciones", where it can
 * change). null while unknown: the chat then says nothing rather than something wrong.
 */
export function useRagPrivateToRemote(refreshKey: string): boolean | null {
  const [value, setValue] = useState<boolean | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    getRagPrivateToRemote(controller.signal).then(setValue, (error: unknown) => {
      if (!isAbortError(error)) setValue(null); // a notice is not worth a toast
    });
    return () => controller.abort();
  }, [refreshKey]);

  return value;
}
