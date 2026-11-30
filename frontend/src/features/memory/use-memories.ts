import { useCallback, useEffect, useState } from 'react';
import {
  ApiError,
  createMemory,
  deleteMemory,
  isAbortError,
  listMemories,
  replaceMemory,
  setMemoryToRemote,
  type Memory,
  type MemoryInput,
  type MemoryLimits,
} from '@/lib/api';
import { notifyError } from '@/lib/notify-error';

/** Outcome of a save: the stored entry, or a message for the form (null when already toasted). */
export type MemorySaveResult = { ok: true; memory: Memory } | { ok: false; message: string | null };

/** State and actions of the memory page. */
export interface UseMemories {
  memories: Memory[];
  limits: MemoryLimits | null;
  sendToRemote: boolean;
  loading: boolean;
  /** Validation and limit errors come back as a message for the form; others go to a toast. */
  save: (input: MemoryInput, id?: string) => Promise<MemorySaveResult>;
  remove: (id: string) => Promise<boolean>;
  setSendToRemote: (enabled: boolean) => Promise<void>;
}

/** The user's memory (ADR-025), loaded when the page opens. */
export function useMemories(): UseMemories {
  const [memories, setMemories] = useState<Memory[]>([]);
  const [limits, setLimits] = useState<MemoryLimits | null>(null);
  const [sendToRemote, setRemote] = useState(false);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const controller = new AbortController();
    listMemories(controller.signal).then(
      (response) => {
        setMemories(response.memories);
        setLimits(response.limits);
        setRemote(response.send_to_remote);
        setLoading(false);
      },
      (error: unknown) => {
        if (isAbortError(error)) return;
        notifyError(error);
        setLoading(false);
      },
    );
    return () => controller.abort();
  }, []);

  const save = useCallback(async (input: MemoryInput, id?: string): Promise<MemorySaveResult> => {
    try {
      if (id) {
        const updated = await replaceMemory(id, input);
        setMemories((prev) => prev.map((m) => (m.id === id ? updated : m)));
        return { ok: true, memory: updated };
      }
      const created = await createMemory(input);
      setMemories((prev) => [...prev, created]);
      return { ok: true, memory: created };
    } catch (error) {
      if (error instanceof ApiError && (error.kind === 'validation' || error.status === 409)) {
        return { ok: false, message: error.message };
      }
      notifyError(error);
      return { ok: false, message: null };
    }
  }, []);

  const remove = useCallback(async (id: string) => {
    try {
      await deleteMemory(id);
      setMemories((prev) => prev.filter((m) => m.id !== id));
      return true;
    } catch (error) {
      notifyError(error);
      return false;
    }
  }, []);

  const setSendToRemote = useCallback(async (enabled: boolean) => {
    try {
      setRemote(await setMemoryToRemote(enabled));
    } catch (error) {
      notifyError(error);
    }
  }, []);

  return { memories, limits, sendToRemote, loading, save, remove, setSendToRemote };
}
