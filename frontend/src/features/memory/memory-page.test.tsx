import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  ApiError,
  createMemory,
  deleteMemory,
  listMemories,
  replaceMemory,
  setMemoryToRemote,
  type Memory,
} from '@/lib/api';
import { FAKE_PASSWORD_ASSIGNMENT } from './fake-secrets';
import { MemoryPage } from './memory-page';

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  listMemories: vi.fn(),
  createMemory: vi.fn(),
  replaceMemory: vi.fn(),
  deleteMemory: vi.fn(),
  setMemoryToRemote: vi.fn(),
}));
vi.mock('@/lib/notify-error', () => ({ notifyError: vi.fn() }));

const AT = '2026-11-30T10:00:00+00:00';

function memory(id: string, text: string, extra: Partial<Memory> = {}): Memory {
  return {
    id,
    category: 'environment',
    text,
    is_active: true,
    archived_at: null,
    created_at: AT,
    updated_at: AT,
    ...extra,
  };
}

const ENV = memory('memory-environment', 'Uso Kali Linux / Ubuntu con zsh.');
const LIMITS = { max_active: 30, max_chars: 200, max_active_chars: 3000 };

function renderPage(memories: Memory[] = [ENV], sendToRemote = false) {
  vi.mocked(listMemories).mockResolvedValue({
    memories,
    limits: LIMITS,
    send_to_remote: sendToRemote,
  });
  const user = userEvent.setup();
  render(<MemoryPage />);
  return { user };
}

beforeEach(() => {
  vi.mocked(createMemory).mockImplementation(async (input) => memory('new', input.text, input));
  vi.mocked(replaceMemory).mockImplementation(async (id, input) =>
    memory(id, input.text, { ...input, archived_at: null }),
  );
  vi.mocked(deleteMemory).mockResolvedValue(undefined);
  vi.mocked(setMemoryToRemote).mockImplementation(async (enabled) => enabled);
});

afterEach(() => {
  vi.clearAllMocks();
});

describe('MemoryPage', () => {
  it('lists entries by category with the limits in use', async () => {
    renderPage([
      ENV,
      memory('a', 'Web sólido', { category: 'level' }),
      memory('b', 'Desactivada', { category: 'level', is_active: false }),
    ]);

    const level = await screen.findByRole('region', { name: 'Nivel' });
    expect(within(level).getByText('Web sólido')).toBeInTheDocument();
    expect(within(level).getByText('Desactivada')).toBeInTheDocument();
    expect(
      within(screen.getByRole('region', { name: 'Entorno' })).getByText(ENV.text),
    ).toBeInTheDocument();
    // Only active entries count against the limits.
    expect(
      screen.getByText(`Activas: 2 de 30 · ${ENV.text.length + 10} de 3000 caracteres`),
    ).toBeInTheDocument();
  });

  it('adds an entry with its category', async () => {
    const { user } = renderPage();
    await screen.findByText(ENV.text);

    await user.click(screen.getByRole('button', { name: 'Añadir' }));
    await user.selectOptions(screen.getByLabelText('Categoría'), 'level');
    await user.type(screen.getByLabelText('Texto'), 'Empezando con Active Directory');
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Añadir' }));

    expect(createMemory).toHaveBeenCalledWith({
      category: 'level',
      text: 'Empezando con Active Directory',
      is_active: true,
    });
    expect(
      await within(screen.getByRole('region', { name: 'Nivel' })).findByText(
        'Empezando con Active Directory',
      ),
    ).toBeInTheDocument();
  });

  it('edits, deactivates and deletes an entry', async () => {
    const { user } = renderPage();
    await screen.findByText(ENV.text);

    await user.click(screen.getByRole('button', { name: `Editar «${ENV.text}»` }));
    const textbox = screen.getByLabelText('Texto');
    expect(textbox).toHaveValue(ENV.text);
    await user.clear(textbox);
    await user.type(textbox, 'Uso Kali en WSL');
    await user.click(screen.getByRole('button', { name: 'Guardar' }));
    expect(replaceMemory).toHaveBeenCalledWith('memory-environment', {
      category: 'environment',
      text: 'Uso Kali en WSL',
      is_active: true,
    });

    await user.click(await screen.findByRole('switch', { name: 'Desactivar «Uso Kali en WSL»' }));
    expect(replaceMemory).toHaveBeenLastCalledWith('memory-environment', {
      category: 'environment',
      text: 'Uso Kali en WSL',
      is_active: false,
    });

    await user.click(screen.getByRole('button', { name: 'Eliminar «Uso Kali en WSL»' }));
    await user.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Eliminar' }),
    );
    expect(deleteMemory).toHaveBeenCalledWith('memory-environment');
    await waitFor(() => expect(screen.queryByText('Uso Kali en WSL')).not.toBeInTheDocument());
  });

  it('shows the limit error in the form', async () => {
    vi.mocked(createMemory).mockRejectedValue(
      new ApiError({
        kind: 'server',
        status: 409,
        code: 'MEMORY_LIMIT',
        message: 'Como mucho 30 memorias activas: desactiva o borra alguna',
        requestId: 'r1',
      }),
    );
    const { user } = renderPage();
    await screen.findByText(ENV.text);

    await user.click(screen.getByRole('button', { name: 'Añadir' }));
    await user.type(screen.getByLabelText('Texto'), 'Una más');
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Añadir' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Como mucho 30 memorias activas');
    expect(screen.getByRole('dialog')).toBeInTheDocument();
  });

  it('archived "in progress" entries go apart and can be reactivated', async () => {
    const archived = memory('c', 'HTB Sau en 10.10.11.224', {
      category: 'in_progress',
      archived_at: AT,
    });
    const { user } = renderPage([ENV, archived]);

    const section = await screen.findByRole('region', { name: 'Archivadas' });
    expect(within(section).getByText(/HTB Sau/)).toBeInTheDocument();
    expect(
      within(screen.getByRole('region', { name: 'En curso' })).queryByText(/HTB Sau/),
    ).not.toBeInTheDocument();

    await user.click(within(section).getByRole('button', { name: /Reactivar/ }));

    expect(replaceMemory).toHaveBeenCalledWith('c', {
      category: 'in_progress',
      text: 'HTB Sau en 10.10.11.224',
      is_active: true,
    });
    await waitFor(() =>
      expect(screen.queryByRole('region', { name: 'Archivadas' })).not.toBeInTheDocument(),
    );
  });

  it('the cloud switch is off by default and says what each state means', async () => {
    const { user } = renderPage();
    const toggle = await screen.findByRole('switch', {
      name: 'Enviar la memoria a modelos de la nube',
    });
    await waitFor(() => expect(toggle).toBeEnabled());
    expect(toggle).not.toBeChecked();
    expect(screen.getByText(/los modelos de la nube responden sin memoria/)).toBeInTheDocument();

    await user.click(toggle);

    expect(setMemoryToRemote).toHaveBeenCalledWith(true);
    expect(
      await screen.findByText(/tu memoria sale de tu red en cada mensaje/),
    ).toBeInTheDocument();
  });
});

describe('MemoryForm warnings', () => {
  async function openForm() {
    const { user } = renderPage();
    await screen.findByText(ENV.text);
    await user.click(screen.getByRole('button', { name: 'Añadir' }));
    return user;
  }

  it('an IP gets the soft notice and still saves', async () => {
    const user = await openForm();

    await user.type(screen.getByLabelText('Texto'), 'HTB Sau en 10.10.11.224');

    const notice = screen.getByText(/Si es de un laboratorio o CTF, adelante/);
    expect(notice).toHaveAttribute('data-kind', 'network');
    expect(
      within(screen.getByRole('dialog')).getByRole('button', { name: 'Añadir' }),
    ).toBeEnabled();
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Añadir' }));
    expect(createMemory).toHaveBeenCalled();
  });

  it('a secret gets the visible warning, but does not block either', async () => {
    const user = await openForm();

    await user.type(screen.getByLabelText('Texto'), FAKE_PASSWORD_ASSIGNMENT);

    const warning = screen.getByText(/Parece una contraseña, una clave o un token/);
    expect(warning).toHaveAttribute('data-kind', 'secret');
    expect(warning.className).toMatch(/text-destructive/);
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Añadir' }));
    expect(createMemory).toHaveBeenCalled();
  });

  it('a hash says it looks like a flag, a hash or a secret', async () => {
    const user = await openForm();

    await user.type(screen.getByLabelText('Texto'), 'hash 5f4dcc3b5aa765d61d8327deb882cf99');

    expect(
      screen.getByText('Parece una flag, un hash o un secreto. Revisa que quieras guardarlo.'),
    ).toBeInTheDocument();
    const add = within(screen.getByRole('dialog')).getByRole('button', { name: 'Añadir' });
    expect(add).toBeEnabled();
    await user.click(add);
    expect(createMemory).toHaveBeenCalled();
  });

  it('keeps the text on one line and within 200 characters', async () => {
    const user = await openForm();
    const textbox = screen.getByLabelText('Texto');

    await user.type(textbox, 'uno{Enter}dos');
    expect(textbox).toHaveValue('uno dos');
    expect(textbox).toHaveAttribute('maxLength', '200');
    expect(screen.getByText('7 / 200')).toBeInTheDocument();
  });
});
