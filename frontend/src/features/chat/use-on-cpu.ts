import { useEffect, useState } from 'react';
import { listModelsOnCpu, type ModelInfo } from '@/lib/api';

/**
 * Whether Ollama runs the model without the GPU. Asked once per reply, when it starts answering:
 * only then is the model loaded for sure. It keeps the last answer until the next reply.
 */
export function useOnCpu(model: ModelInfo | undefined, answering: boolean): boolean {
  const [onCpu, setOnCpu] = useState<string | null>(null);
  const name = model && !model.remote && model.provider === 'ollama' ? model.name : null;

  useEffect(() => {
    if (!answering || name === null) return;
    // Not cancelled when the reply ends: a short one may end before this answers.
    listModelsOnCpu().then(
      ({ models }) => setOnCpu(models.includes(name) ? name : null),
      () => undefined, // only a hint: the reply goes on without it
    );
  }, [answering, name]);

  return name !== null && onCpu === name;
}
