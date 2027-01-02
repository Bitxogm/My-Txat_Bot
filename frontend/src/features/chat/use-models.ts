import { useCallback, useEffect, useRef, useState } from 'react';
import {
  isAbortError,
  listModels,
  type ModelInfo,
  type ModelsResponse,
  type UnavailableProvider,
} from '@/lib/api';
import { notifyError } from '@/lib/notify-error';

export type ModelsStatus = 'loading' | 'ready' | 'error';

export interface UseModels {
  models: ModelInfo[];
  /** Providers that failed, with the reason. */
  unavailable: UnavailableProvider[];
  selected: string;
  select: (name: string) => void;
  status: ModelsStatus;
  reload: () => void;
  /** DEFAULT_MODEL of the backend, if it is in the list. */
  defaultModel: string | null;
}

/**
 * The model to select when there is none or it is gone: the default one, or the first local one.
 * Never a cloud one instead of a local one, or while Ollama is down: the messages would leave the
 * network without the user having chosen it. "" leaves the choice to them.
 */
function pickModel(response: ModelsResponse, previous: ModelInfo | undefined): string {
  const { models, unavailable, default_model: defaultModel } = response;
  const onlyLocal =
    previous !== undefined ? !previous.remote : unavailable.some((p) => p.name === 'ollama');
  const allowed = onlyLocal ? models.filter((m) => !m.remote) : models;
  const model =
    allowed.find((m) => m.name === defaultModel) ?? allowed.find((m) => !m.remote) ?? allowed[0];
  return model?.name ?? '';
}

export function useModels(): UseModels {
  const [models, setModels] = useState<ModelInfo[]>([]);
  const [unavailable, setUnavailable] = useState<UnavailableProvider[]>([]);
  const [selected, setSelected] = useState('');
  const [status, setStatus] = useState<ModelsStatus>('loading');
  const [attempt, setAttempt] = useState(0);
  const [defaultModel, setDefaultModel] = useState<string | null>(null);

  // The models of the previous load: whether the one that is gone was local.
  const known = useRef<ModelInfo[]>([]);

  useEffect(() => {
    const controller = new AbortController();
    listModels(controller.signal).then(
      (response) => {
        const before = known.current;
        known.current = response.models;
        setModels(response.models);
        setUnavailable(response.unavailable);
        setDefaultModel(
          response.models.some((m) => m.name === response.default_model)
            ? response.default_model
            : null,
        );
        setSelected((current) =>
          response.models.some((m) => m.name === current)
            ? current
            : pickModel(
                response,
                before.find((m) => m.name === current),
              ),
        );
        setStatus('ready');
      },
      (error: unknown) => {
        if (isAbortError(error)) return;
        notifyError(error);
        setStatus('error');
      },
    );
    return () => controller.abort();
  }, [attempt]);

  const reload = useCallback(() => {
    setStatus('loading');
    setAttempt((n) => n + 1);
  }, []);

  return { models, unavailable, selected, select: setSelected, status, reload, defaultModel };
}
