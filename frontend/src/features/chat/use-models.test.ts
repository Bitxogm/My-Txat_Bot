import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { listModels, type ModelInfo, type ModelsResponse } from '@/lib/api';
import { useModels } from './use-models';

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  listModels: vi.fn(),
}));

function model(name: string, remote: boolean): ModelInfo {
  return {
    name,
    label: null,
    size_bytes: 0,
    family: null,
    parameter_size: null,
    quantization: null,
    remote,
    vision: false,
    provider: remote ? 'groq' : 'ollama',
  };
}

const LOCAL = model('local:9b', false);
const CLOUD = model('groq/a', true);
const OLLAMA_DOWN = [{ name: 'ollama', message: 'caído' }];

function respond(models: ModelInfo[], rest: Partial<ModelsResponse> = {}) {
  vi.mocked(listModels).mockResolvedValue({
    models,
    unavailable: [],
    default_model: null,
    ...rest,
  });
}

async function load() {
  const { result } = renderHook(() => useModels());
  await waitFor(() => expect(result.current.status).toBe('ready'));
  return result;
}

beforeEach(() => vi.clearAllMocks());

describe('useModels', () => {
  it.each([null, CLOUD.name])(
    'never changes a local model that is gone for a cloud one (default %s)',
    async (defaultModel) => {
      respond([LOCAL, CLOUD], { default_model: LOCAL.name });
      const result = await load();
      expect(result.current.selected).toBe(LOCAL.name);

      respond([CLOUD], { default_model: defaultModel, unavailable: OLLAMA_DOWN });
      act(() => result.current.reload());

      await waitFor(() => expect(result.current.selected).toBe(''));
      expect(result.current.models).toEqual([CLOUD]);
    },
  );

  it('chooses no cloud model at the start while Ollama is down', async () => {
    respond([CLOUD], { unavailable: OLLAMA_DOWN });
    expect((await load()).current.selected).toBe('');
  });

  it('prefers a local model, and a cloud one if there is nothing else', async () => {
    respond([CLOUD, LOCAL]);
    expect((await load()).current.selected).toBe(LOCAL.name);
    respond([CLOUD]);
    expect((await load()).current.selected).toBe(CLOUD.name);
  });

  it('goes back to a local model when Ollama returns', async () => {
    respond([CLOUD], { unavailable: OLLAMA_DOWN });
    const result = await load();
    respond([LOCAL, CLOUD]);
    act(() => result.current.reload());
    await waitFor(() => expect(result.current.selected).toBe(LOCAL.name));
  });
});
