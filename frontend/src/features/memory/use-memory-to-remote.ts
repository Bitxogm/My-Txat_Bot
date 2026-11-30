import { useEffect, useState } from 'react';
import { isAbortError, listMemories } from '@/lib/api';

/**
 * Whether the memory also goes to cloud models (ADR-025), for the chat's notice. Read again every
 * time `refreshKey` changes (e.g. when coming back from the memory page, where it can change).
 * null while unknown: the chat then says nothing rather than something wrong.
 */
export function useMemoryToRemote(refreshKey: string): boolean | null {
  const [value, setValue] = useState<boolean | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    listMemories(controller.signal).then(
      (response) => setValue(response.send_to_remote),
      (error: unknown) => {
        if (!isAbortError(error)) setValue(null); // a notice is not worth a toast
      },
    );
    return () => controller.abort();
  }, [refreshKey]);

  return value;
}
