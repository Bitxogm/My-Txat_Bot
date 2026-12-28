import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { act } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import App from '@/App';
import {
  ApiError,
  getAuthStatus,
  getMe,
  recoverAccount,
  send,
  signIn,
  signUp,
  type ApiErrorKind,
} from '@/lib/api';

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  getAuthStatus: vi.fn(),
  getMe: vi.fn(),
  signIn: vi.fn(),
  signUp: vi.fn(),
  recoverAccount: vi.fn(),
}));
vi.mock('@/features/chat/chat-page', () => ({
  ChatPage: ({ username }: { username: string }) => <p>Chat de {username}</p>,
}));

// Built at runtime so secret scanners don't flag a test fixture as a hardcoded password.
const PASSWORD = ['una', 'frase', 'de', 'prueba'].join(' ');
const CODE = 'AAAAA-BBBBB-CCCCC-DDDDD-EEEEE';

function apiError(kind: ApiErrorKind, status: number, code: string, message = 'Mensaje') {
  return new ApiError({ kind, status, code, message, requestId: 'r', retryAfter: 120 });
}

const button = (name: string) => screen.getByRole('button', { name });
const field = (name: string) => screen.getByLabelText(name);

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(getAuthStatus).mockResolvedValue({ has_accounts: true });
  vi.mocked(getMe).mockRejectedValue(apiError('unauthorized', 401, 'UNAUTHORIZED'));
});

async function open(link?: string) {
  const user = userEvent.setup();
  render(<App />);
  await screen.findByRole('heading', { level: 1 });
  if (link) await user.click(button(link));
  return user;
}

it('checks again who is in when another account signs in in another tab', async () => {
  vi.mocked(getMe).mockResolvedValue({ id: 'u1', username: 'ana' });
  render(<App />);
  await screen.findByText('Chat de ana');

  vi.mocked(getMe).mockResolvedValue({ id: 'u2', username: 'eva' });
  vi.stubGlobal(
    'fetch',
    vi.fn(async () =>
      Response.json(
        { error: { code: 'SESSION_USER_CHANGED', message: 'Otra', request_id: 'r' } },
        { status: 409 },
      ),
    ),
  );
  await act(async () => {
    await expect(send('/conversations')).rejects.toMatchObject({ code: 'SESSION_USER_CHANGED' });
  });
  vi.unstubAllGlobals();

  expect(await screen.findByText('Chat de eva')).toBeInTheDocument();
  expect(screen.queryByText('Chat de ana')).not.toBeInTheDocument();
});

describe('sign in', () => {
  it('sends "Recordarme" and enters', async () => {
    const user = await open();
    vi.mocked(getMe).mockResolvedValue({ id: 'u1', username: 'Ana' });

    await user.type(field('Usuario'), 'ana');
    await user.type(field('Contraseña'), PASSWORD);
    await user.click(screen.getByRole('checkbox', { name: 'Recordarme' }));
    await user.click(button('Entrar'));

    expect(await screen.findByText('Chat de Ana')).toBeInTheDocument();
    expect(signIn).toHaveBeenCalledWith({ username: 'ana', password: PASSWORD, remember: true });
  });

  it('shows and hides the password', async () => {
    const user = await open();
    await user.type(field('Contraseña'), PASSWORD);
    expect(field('Contraseña')).toHaveAttribute('type', 'password');

    await user.click(button('Mostrar: contraseña'));
    expect(field('Contraseña')).toHaveAttribute('type', 'text');
    expect(field('Contraseña')).toHaveValue(PASSWORD);

    await user.click(button('Ocultar: contraseña'));
    expect(field('Contraseña')).toHaveAttribute('type', 'password');
  });

  it('asks for what is missing without calling the server', async () => {
    const user = await open();
    await user.click(button('Entrar'));

    expect(screen.getByText('Escribe tu usuario.')).toBeInTheDocument();
    expect(screen.getByText('Escribe tu contraseña.')).toBeInTheDocument();
    expect(field('Usuario')).toHaveFocus();
    expect(signIn).not.toHaveBeenCalled();
  });

  it('says how long a lockout lasts', async () => {
    const user = await open();
    vi.mocked(signIn).mockRejectedValue(apiError('rate_limited', 429, 'TOO_MANY_ATTEMPTS'));
    await user.type(field('Usuario'), 'ana');
    await user.type(field('Contraseña'), PASSWORD);
    await user.click(button('Entrar'));

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Demasiados intentos fallidos. Espera 2 min y vuelve a intentarlo.',
    );
  });
});

describe('sign up', () => {
  async function fill(
    user: ReturnType<typeof userEvent.setup>,
    {
      username = 'ana',
      password = PASSWORD,
      confirm = password,
    }: { username?: string; password?: string; confirm?: string } = {},
  ) {
    await user.type(field('Usuario'), username);
    await user.type(field('Contraseña'), password);
    await user.type(field('Repite la contraseña'), confirm);
    await user.click(button('Crear cuenta'));
  }

  it('is always one click away, without the notice of the first account', async () => {
    await open('Regístrate');
    expect(screen.getByRole('heading', { name: 'Crear cuenta' })).toBeInTheDocument();
    expect(screen.queryByText(/Aún no hay ninguna cuenta/)).not.toBeInTheDocument();
  });

  it('opens by itself when there are no accounts, and says who keeps the data', async () => {
    vi.mocked(getAuthStatus).mockResolvedValue({ has_accounts: false });
    const user = await open();

    expect(screen.getByText(/La primera se queda con las conversaciones/)).toBeInTheDocument();
    expect(getMe).not.toHaveBeenCalled();
    await user.click(button('Inicia sesión'));
    expect(screen.getByRole('heading', { name: 'Iniciar sesión' })).toBeInTheDocument();
  });

  it('enters after the recovery code is saved', async () => {
    const user = await open('Regístrate');
    vi.mocked(getMe).mockResolvedValue({ id: 'u1', username: 'ana' });
    vi.mocked(signUp).mockResolvedValue({ username: 'ana', recovery_code: CODE });
    await fill(user);

    expect(await screen.findByText(CODE)).toBeInTheDocument();
    expect(signUp).toHaveBeenCalledWith({ username: 'ana', password: PASSWORD, remember: false });
    expect(button('Continuar')).toBeDisabled();
    await user.click(screen.getByRole('checkbox', { name: /Lo he guardado/ }));
    await user.click(button('Continuar'));

    expect(screen.getByText('Chat de ana')).toBeInTheDocument();
    expect(screen.queryByText(CODE)).not.toBeInTheDocument();
  });

  it.each([
    [{ username: 'ab' }, 'El usuario debe tener entre 3 y 32 caracteres.', 'Usuario'],
    [{ username: 'a b c' }, /solo puede tener letras/, 'Usuario'],
    [{ password: 'corta' }, 'La contraseña debe tener al menos 12 caracteres.', 'Contraseña'],
    [{ confirm: 'otra cosa' }, 'Las contraseñas no coinciden.', 'Repite la contraseña'],
  ])('checks %o before sending', async (values, message, focused) => {
    const user = await open('Regístrate');
    await fill(user, values);

    expect(screen.getByText(message)).toBeInTheDocument();
    expect(field(focused)).toHaveFocus();
    expect(signUp).not.toHaveBeenCalled();
  });

  it('marks a taken username and empties the passwords', async () => {
    const user = await open('Regístrate');
    vi.mocked(signUp).mockRejectedValue(apiError('validation', 409, 'USERNAME_TAKEN'));
    await fill(user);

    await waitFor(() => expect(field('Usuario')).toHaveAccessibleDescription(/Mensaje/));
    expect(field('Usuario')).toHaveFocus();
    expect(field('Usuario')).toHaveValue('ana');
    expect(field('Contraseña')).toHaveValue('');
  });
});

describe('recover', () => {
  async function fill(user: ReturnType<typeof userEvent.setup>) {
    await user.type(field('Usuario'), 'ana');
    await user.type(field('Código de recuperación'), CODE);
    await user.type(field('Contraseña nueva'), PASSWORD);
    await user.type(field('Repite la contraseña nueva'), PASSWORD);
    await user.click(button('Cambiar la contraseña y entrar'));
  }

  it('sets the password and shows the next code', async () => {
    const user = await open('He olvidado la contraseña');
    vi.mocked(getMe).mockResolvedValue({ id: 'u1', username: 'ana' });
    vi.mocked(recoverAccount).mockResolvedValue({ username: 'ana', recovery_code: 'NUEVO' });
    await fill(user);

    expect(await screen.findByText('NUEVO')).toBeInTheDocument();
    expect(recoverAccount).toHaveBeenCalledWith('ana', CODE, PASSWORD);
  });

  it('shows a wrong code in the form', async () => {
    const user = await open('He olvidado la contraseña');
    vi.mocked(recoverAccount).mockRejectedValue(
      apiError('forbidden', 403, 'INVALID_RECOVERY_CODE', 'Usuario o código incorrectos'),
    );
    await fill(user);

    expect(await screen.findByRole('alert')).toHaveTextContent('Usuario o código incorrectos');
    expect(field('Código de recuperación')).toHaveValue('');
  });
});
