import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { ModelInfo } from '@/lib/api';
import { ModelSelect } from './model-select';

function model(name: string, remote: boolean, rest: Partial<ModelInfo> = {}): ModelInfo {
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
    ...rest,
  };
}

const LOCAL = model('qwen3.5:9b', false);
const FORBIDDEN = {
  name: 'groq',
  message: 'groq no disponible: rechazó la conexión (403). Si usas VPN, prueba a desactivarla.',
};

async function open(props: Partial<Parameters<typeof ModelSelect>[0]> = {}) {
  const user = userEvent.setup();
  const all = {
    models: [LOCAL],
    unavailable: [],
    value: 'qwen3.5:9b',
    onChange: vi.fn(),
    status: 'ready' as const,
    onReload: vi.fn(),
    ...props,
  };
  const { rerender } = render(<ModelSelect {...all} />);
  await user.click(screen.getByRole('combobox', { name: 'Modelo' }));
  return {
    user,
    ...all,
    update: (next: typeof props) => rerender(<ModelSelect {...all} {...next} />),
  };
}

describe('ModelSelect', () => {
  it('groups local and cloud models, with how many there are', async () => {
    await open({ models: [LOCAL, model('groq/a', true), model('groq/b', true)] });

    const local = screen.getByRole('group', { name: 'Local · 1' });
    const cloud = screen.getByRole('group', { name: 'Nube (sale de tu red) · 2' });
    expect(within(local).getByRole('option', { name: 'qwen3.5:9b' })).toBeInTheDocument();
    expect(within(cloud).getAllByRole('option')).toHaveLength(2);
  });

  it('omits the cloud group when there are no cloud models', async () => {
    await open();
    expect(screen.queryByRole('group', { name: /Nube/ })).not.toBeInTheDocument();
  });

  it('marks the models that can see images', async () => {
    await open({ models: [model('ve', false, { vision: true }), model('no-ve', false)] });
    expect(screen.getByRole('option', { name: /^ve.*ve imágenes$/ })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'no-ve' })).toBeInTheDocument();
  });

  it('shows the readable name and sends the whole id', async () => {
    const id = 'magnitude/hf:SC117/largo';
    const named = model(id, true, { label: 'Qwen Flash', provider: 'magnitude' });
    const { user, onChange, update } = await open({ models: [LOCAL, named] });

    const option = screen.getByRole('option', { name: /Qwen Flash/ });
    expect(option).toHaveTextContent('magnitude');
    expect(option).not.toHaveTextContent('hf:SC117');
    await user.click(option);

    expect(onChange).toHaveBeenCalledExactlyOnceWith(id);
    update({ models: [LOCAL, named], value: id });
    expect(screen.getByRole('combobox')).toHaveTextContent(/Nube:\s*Qwen Flash/);
  });

  it('tells apart two models with the same name', async () => {
    await open({
      models: [model('x/1', true, { label: 'Igual' }), model('y/1', true, { label: 'Igual' })],
      value: '',
    });
    expect(screen.getByRole('option', { name: /x\/1/ })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: /y\/1/ })).toBeInTheDocument();
  });

  it('does not let a cloud model pass for a local one', async () => {
    await open({ models: [LOCAL, model('groq/x', true, { label: 'QWEN3.5:9b' })] });
    expect(screen.getByRole('option', { name: /QWEN3.5:9b \(groq\/x\)/ })).toBeInTheDocument();
    expect(screen.getByRole('combobox', { hidden: true })).not.toHaveTextContent('Nube');
  });

  it('says why a provider is missing and retries without closing', async () => {
    const { user, onChange, onReload, update } = await open({ unavailable: [FORBIDDEN] });

    const group = screen.getByRole('group', { name: 'groq' });
    await user.click(within(group).getByRole('option', { name: /403.*VPN.*Reintentar/ }));

    expect(onReload).toHaveBeenCalledOnce();
    expect(onChange).not.toHaveBeenCalled();
    update({ unavailable: [FORBIDDEN], status: 'loading' });
    expect(screen.getByText('Reintentando…')).toBeInTheDocument();

    update({ models: [LOCAL, model('groq/a', true)], unavailable: [] });
    expect(screen.getByRole('option', { name: 'groq/a' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('option')).not.toBeInTheDocument();
  });

  it('can be opened with no models when a provider failed', async () => {
    await open({ models: [], value: '', unavailable: [FORBIDDEN] });
    expect(screen.getByRole('option', { name: /403/ })).toBeInTheDocument();
  });
});
