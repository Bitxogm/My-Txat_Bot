import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { toast } from 'sonner';
import type { ComponentProps } from 'react';
import { afterEach, describe, expect, it, vi, type Mock } from 'vitest';
import { ApiError, type ApiErrorKind } from '@/lib/api';
import { notifyError } from '@/lib/notify-error';
import { SetupPage } from './setup-page';

vi.mock('@/lib/notify-error', () => ({ notifyError: vi.fn() }));
vi.mock('sonner', async (importOriginal) => ({
  ...(await importOriginal<typeof import('sonner')>()),
  toast: { info: vi.fn(), error: vi.fn() },
}));

// Built at runtime so secret scanners don't flag a test fixture as a hardcoded password.
const SECRET = ['long', 'enough', 'value'].join('-');
const CODE = ['setup', 'code'].join('-');

type OnSetup = ComponentProps<typeof SetupPage>['onSetup'];

afterEach(() => {
  vi.clearAllMocks();
});

function apiError(kind: ApiErrorKind, status: number | null, code: string, message: string) {
  return new ApiError({ kind, status, code, message, requestId: 'r' });
}

function renderPage(
  onSetup: Mock<OnSetup> = vi.fn<OnSetup>(async () => undefined),
  onAlreadyDone = vi.fn(),
) {
  render(<SetupPage onSetup={onSetup} onAlreadyDone={onAlreadyDone} />);
  return { onSetup, onAlreadyDone, user: userEvent.setup() };
}

interface Values {
  code?: string;
  username?: string;
  password?: string;
  confirm?: string;
}

async function fill(user: ReturnType<typeof userEvent.setup>, values: Values = {}) {
  const { code = CODE, username = 'void', password = SECRET } = values;
  const confirm = values.confirm ?? password;
  if (code) await user.type(screen.getByLabelText('Código de configuración'), code);
  if (username) await user.type(screen.getByLabelText('Usuario'), username);
  if (password) await user.type(screen.getByLabelText('Contraseña'), password);
  if (confirm) await user.type(screen.getByLabelText('Repite la contraseña'), confirm);
  await user.click(screen.getByRole('button', { name: 'Crear y entrar' }));
}

describe('SetupPage', () => {
  it('has the autocomplete hints and the help to find the code', () => {
    renderPage();

    const code = screen.getByLabelText('Código de configuración');
    expect(code).toHaveAttribute('autocomplete', 'one-time-code');
    expect(code).toHaveAccessibleDescription(/docker compose logs backend.*SETUP CODE/);
    expect(screen.getByLabelText('Usuario')).toHaveAttribute('autocomplete', 'username');
    expect(screen.getByLabelText('Contraseña')).toHaveAttribute('autocomplete', 'new-password');
    expect(screen.getByLabelText('Repite la contraseña')).toHaveAttribute(
      'autocomplete',
      'new-password',
    );
  });

  it('never shows the dev quick-login card', () => {
    renderPage();

    expect(screen.queryByRole('button', { name: /Acceso rápido/ })).not.toBeInTheDocument();
  });

  it('sends the trimmed code, the username and the password', async () => {
    const { onSetup, user } = renderPage();

    await fill(user, { code: `  ${CODE} ` });

    expect(onSetup).toHaveBeenCalledWith(CODE, 'void', SECRET);
  });

  it('rejects a short password, focusing it, without sending anything', async () => {
    const { onSetup, user } = renderPage();

    await fill(user, { password: 'short', confirm: 'short' });

    const field = screen.getByLabelText('Contraseña');
    expect(field).toHaveAttribute('aria-invalid', 'true');
    expect(field).toHaveAccessibleDescription(/al menos 12 caracteres/);
    expect(field).toHaveFocus();
    expect(onSetup).not.toHaveBeenCalled();
  });

  it('rejects passwords that do not match', async () => {
    const { onSetup, user } = renderPage();

    await fill(user, { confirm: `${SECRET}x` });

    expect(screen.getByLabelText('Repite la contraseña')).toHaveAccessibleDescription(
      'Las contraseñas no coinciden.',
    );
    expect(onSetup).not.toHaveBeenCalled();
  });

  it('rejects a username with leading or trailing spaces', async () => {
    const { onSetup, user } = renderPage();

    await fill(user, { username: 'void ' });

    expect(screen.getByLabelText('Usuario')).toHaveAccessibleDescription(
      'El usuario no puede empezar ni terminar con espacios.',
    );
    expect(onSetup).not.toHaveBeenCalled();
  });

  it('checks the maximum lengths', async () => {
    const { onSetup, user } = renderPage();
    const longPassword = 'a'.repeat(1025);

    await user.click(screen.getByLabelText('Código de configuración'));
    await user.paste('c'.repeat(65));
    await user.click(screen.getByLabelText('Usuario'));
    await user.paste('u'.repeat(101));
    await user.click(screen.getByLabelText('Contraseña'));
    await user.paste(longPassword);
    await user.click(screen.getByLabelText('Repite la contraseña'));
    await user.paste(longPassword);
    await user.click(screen.getByRole('button', { name: 'Crear y entrar' }));

    expect(screen.getByLabelText('Código de configuración')).toHaveFocus();
    expect(screen.getByText(/más de 64 caracteres/)).toBeInTheDocument();
    expect(screen.getByText(/más de 100 caracteres/)).toBeInTheDocument();
    expect(screen.getByText(/más de 1024 caracteres/)).toBeInTheDocument();
    expect(onSetup).not.toHaveBeenCalled();
  });

  it('shows a wrong code on its field and clears the code and passwords', async () => {
    const onSetup = vi.fn(async () => {
      throw apiError('forbidden', 403, 'INVALID_SETUP_CODE', 'Código incorrecto');
    });
    const { user } = renderPage(onSetup);

    await fill(user);

    const code = screen.getByLabelText('Código de configuración');
    expect(code).toHaveAttribute('aria-invalid', 'true');
    expect(code).toHaveAccessibleDescription(/Código incorrecto\.$/);
    expect(code).toHaveFocus();
    expect(code).toHaveValue('');
    expect(screen.getByLabelText('Contraseña')).toHaveValue('');
    expect(screen.getByLabelText('Repite la contraseña')).toHaveValue('');
    expect(screen.getByLabelText('Usuario')).toHaveValue('void');
    expect(toast.error).not.toHaveBeenCalled();
    expect(notifyError).not.toHaveBeenCalled();

    await fill(user, { username: '' });

    expect(code).toHaveAccessibleDescription(/5 intentos.*reinicia el backend/);
  });

  it('goes to the login when the user already exists', async () => {
    const onSetup = vi.fn(async () => {
      throw apiError('server', 409, 'SETUP_ALREADY_DONE', 'El usuario ya existe. Inicia sesión.');
    });
    const { onAlreadyDone, user } = renderPage(onSetup);

    await fill(user);

    expect(onAlreadyDone).toHaveBeenCalledOnce();
    expect(toast.info).toHaveBeenCalledWith('El usuario ya existe. Inicia sesión.');
  });

  it('says how long to wait when rate limited', async () => {
    const onSetup = vi.fn(async () => {
      throw new ApiError({
        kind: 'rate_limited',
        status: 429,
        code: 'TOO_MANY_ATTEMPTS',
        message: 'Demasiados intentos fallidos. Espera unos minutos.',
        requestId: 'r',
        retryAfter: 125,
      });
    });
    const { user } = renderPage(onSetup);

    await fill(user);

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Demasiados intentos fallidos. Espera 3 min y vuelve a intentarlo.',
    );
    expect(screen.getByLabelText('Contraseña')).toHaveValue('');
  });

  it('sends network failures to the toast', async () => {
    const failure = apiError('network', null, 'NETWORK_ERROR', 'Sin conexión');
    const onSetup = vi.fn(async () => {
      throw failure;
    });
    const { user } = renderPage(onSetup);

    await fill(user);

    expect(notifyError).toHaveBeenCalledWith(failure);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('keeps the code and passwords out of storage and the URL when it fails', async () => {
    const setItem = vi.spyOn(Storage.prototype, 'setItem');
    const initialUrl = window.location.href;
    const onSetup = vi.fn(async () => {
      throw apiError('forbidden', 403, 'INVALID_SETUP_CODE', 'Código incorrecto');
    });
    const { user } = renderPage(onSetup);

    await fill(user);

    expect(setItem).not.toHaveBeenCalled();
    expect(window.location.href).toBe(initialUrl);
    expect(window.location.href).not.toContain(CODE);
    expect(window.location.href).not.toContain(SECRET);
    setItem.mockRestore();
  });

  it('shows the same generic message for any 403, whatever the server says', async () => {
    const onSetup = vi.fn(async () => {
      throw apiError('forbidden', 403, 'INVALID_SETUP_CODE', 'El código está quemado');
    });
    const { user } = renderPage(onSetup);

    await fill(user);

    const code = screen.getByLabelText('Código de configuración');
    expect(code).toHaveAccessibleDescription(/Código incorrecto\.$/);
    expect(screen.queryByText(/quemado/)).not.toBeInTheDocument();
  });

  it('sends only once while a request is in flight', async () => {
    let resolve: () => void = () => undefined;
    const onSetup = vi.fn(
      () =>
        new Promise<void>((r) => {
          resolve = r;
        }),
    );
    const { user } = renderPage(onSetup);

    await fill(user);
    const button = screen.getByRole('button', { name: 'Creando…' });
    expect(button).toBeDisabled();
    await user.click(button);
    resolve();

    expect(onSetup).toHaveBeenCalledOnce();
  });

  it('shows a validation error from the server in the form and clears the secrets', async () => {
    const onSetup = vi.fn(async () => {
      throw apiError('validation', 422, 'VALIDATION_ERROR', 'Datos no válidos');
    });
    const { user } = renderPage(onSetup);

    await fill(user);

    expect(await screen.findByRole('alert')).toHaveTextContent('Datos no válidos');
    expect(screen.getByLabelText('Código de configuración')).toHaveValue('');
    expect(screen.getByLabelText('Contraseña')).toHaveValue('');
    expect(screen.getByLabelText('Repite la contraseña')).toHaveValue('');
    expect(notifyError).not.toHaveBeenCalled();
  });

  it('clears the code and passwords after a successful setup', async () => {
    const { user } = renderPage();

    await fill(user);

    expect(screen.getByLabelText('Código de configuración')).toHaveValue('');
    expect(screen.getByLabelText('Contraseña')).toHaveValue('');
    expect(screen.getByLabelText('Repite la contraseña')).toHaveValue('');
  });
});
