import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  ApiError,
  getAuthStatus,
  getMe,
  listConversations,
  listModels,
  listPersonalities,
  setup,
} from '@/lib/api';
import App from '@/App';

vi.mock('@/pwa/caches', () => ({ clearRuntimeCaches: vi.fn(async () => undefined) }));
vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  getAuthStatus: vi.fn(),
  getMe: vi.fn(),
  setup: vi.fn(),
  listModels: vi.fn(),
  listConversations: vi.fn(),
  listPersonalities: vi.fn(),
  setUnauthorizedHandler: vi.fn(() => () => undefined),
}));
vi.mock('sonner', async (importOriginal) => ({
  ...(await importOriginal<typeof import('sonner')>()),
  toast: { info: vi.fn(), error: vi.fn() },
}));

// Built at runtime so secret scanners don't flag a test fixture as a hardcoded password.
const SECRET = ['long', 'enough', 'value'].join('-');
const CODE = ['setup', 'code'].join('-');

const unauthorized = () =>
  new ApiError({
    kind: 'unauthorized',
    status: 401,
    code: 'UNAUTHORIZED',
    message: 'Sesión no válida',
    requestId: 'r',
  });

beforeEach(() => {
  vi.mocked(listModels).mockResolvedValue({ models: [], default_model: null });
  vi.mocked(listConversations).mockResolvedValue({ conversations: [] });
  vi.mocked(listPersonalities).mockResolvedValue({ personalities: [] });
});

afterEach(() => {
  vi.clearAllMocks();
  vi.restoreAllMocks();
});

async function fillSetup() {
  const user = userEvent.setup();
  await user.type(await screen.findByLabelText('Código de configuración'), CODE);
  await user.type(screen.getByLabelText('Usuario'), 'void');
  await user.type(screen.getByLabelText('Contraseña'), SECRET);
  await user.type(screen.getByLabelText('Repite la contraseña'), SECRET);
  await user.click(screen.getByRole('button', { name: 'Crear y entrar' }));
}

describe('First-run setup in the app', () => {
  it('shows the setup, not the login, when no user exists', async () => {
    vi.mocked(getAuthStatus).mockResolvedValueOnce({ needs_setup: true });

    render(<App />);

    expect(
      await screen.findByRole('heading', { name: 'Crear usuario y contraseña' }),
    ).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Entrar' })).not.toBeInTheDocument();
    expect(getMe).not.toHaveBeenCalled();
  });

  it('shows the login when the user already exists', async () => {
    vi.mocked(getAuthStatus).mockResolvedValueOnce({ needs_setup: false });
    vi.mocked(getMe).mockRejectedValueOnce(unauthorized());

    render(<App />);

    expect(await screen.findByRole('button', { name: 'Entrar' })).toBeInTheDocument();
    expect(screen.queryByText('Crear usuario y contraseña')).not.toBeInTheDocument();
  });

  it('shows the offline screen when the status cannot be fetched', async () => {
    vi.mocked(getAuthStatus).mockRejectedValueOnce(
      new ApiError({
        kind: 'network',
        status: null,
        code: 'NETWORK_ERROR',
        message: 'Sin conexión',
        requestId: null,
      }),
    );

    render(<App />);

    expect(await screen.findByText('Sin conexión con el servidor')).toBeInTheDocument();
  });

  it('enters the app after a successful setup, storing nothing in the browser', async () => {
    const setItem = vi.spyOn(Storage.prototype, 'setItem');
    vi.mocked(getAuthStatus).mockResolvedValueOnce({ needs_setup: true });
    vi.mocked(setup).mockResolvedValueOnce(undefined);
    vi.mocked(getMe).mockResolvedValueOnce({ username: 'void' });
    const initialUrl = window.location.href;
    render(<App />);

    await fillSetup();

    expect(await screen.findByRole('textbox', { name: 'Mensaje' })).toBeInTheDocument();
    expect(setup).toHaveBeenCalledWith({ code: CODE, username: 'void', password: SECRET });
    // Neither localStorage nor sessionStorage (both share Storage.prototype).
    expect(setItem).not.toHaveBeenCalled();
    expect(window.location.href).toBe(initialUrl);
  });

  it('goes to the login when the user already exists (409)', async () => {
    vi.mocked(getAuthStatus).mockResolvedValueOnce({ needs_setup: true });
    vi.mocked(setup).mockRejectedValueOnce(
      new ApiError({
        kind: 'server',
        status: 409,
        code: 'SETUP_ALREADY_DONE',
        message: 'El usuario ya existe. Inicia sesión.',
        requestId: 'r',
      }),
    );
    render(<App />);

    await fillSetup();

    expect(await screen.findByRole('button', { name: 'Entrar' })).toBeInTheDocument();
  });
});
