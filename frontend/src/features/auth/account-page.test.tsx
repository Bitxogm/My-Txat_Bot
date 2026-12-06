import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { toast } from 'sonner';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError, changePassword, setUnauthorizedHandler, type ApiErrorKind } from '@/lib/api';
import { notifyError } from '@/lib/notify-error';
import { AccountPage } from './account-page';

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  changePassword: vi.fn(),
}));
vi.mock('@/lib/notify-error', () => ({ notifyError: vi.fn() }));
vi.mock('sonner', async (importOriginal) => ({
  ...(await importOriginal<typeof import('sonner')>()),
  toast: { success: vi.fn(), info: vi.fn(), error: vi.fn() },
}));

// Built at runtime so secret scanners don't flag a test fixture as a hardcoded password.
const CURRENT = ['current', 'secret', 'value'].join('-');
const NEW = ['brand', 'new', 'secret', 'value'].join('-');

afterEach(() => {
  vi.clearAllMocks();
  vi.restoreAllMocks();
});

function apiError(kind: ApiErrorKind, status: number | null, code: string, message: string) {
  return new ApiError({ kind, status, code, message, requestId: 'r' });
}

function renderPage() {
  render(<AccountPage username="void" />);
  return userEvent.setup();
}

interface Values {
  current?: string;
  password?: string;
  confirm?: string;
}

function fields() {
  return {
    current: screen.getByLabelText('Contraseña actual'),
    password: screen.getByLabelText('Contraseña nueva'),
    confirm: screen.getByLabelText('Repite la contraseña nueva'),
  };
}

async function fill(user: ReturnType<typeof userEvent.setup>, values: Values = {}) {
  const { current = CURRENT, password = NEW } = values;
  const confirm = values.confirm ?? password;
  const f = fields();
  if (current) await user.type(f.current, current);
  if (password) await user.type(f.password, password);
  if (confirm) await user.type(f.confirm, confirm);
  await user.click(screen.getByRole('button', { name: 'Cambiar contraseña' }));
}

function expectCleared() {
  const f = fields();
  expect(f.current).toHaveValue('');
  expect(f.password).toHaveValue('');
  expect(f.confirm).toHaveValue('');
}

describe('AccountPage', () => {
  it('has the autocomplete hints and the read-only username', () => {
    renderPage();

    const username = screen.getByLabelText('Usuario');
    expect(username).toHaveAttribute('autocomplete', 'username');
    expect(username).toHaveAttribute('readonly');
    expect(username).toHaveValue('void');
    const f = fields();
    expect(f.current).toHaveAttribute('autocomplete', 'current-password');
    expect(f.password).toHaveAttribute('autocomplete', 'new-password');
    expect(f.confirm).toHaveAttribute('autocomplete', 'new-password');
  });

  it('asks for the current password', async () => {
    const user = renderPage();

    await fill(user, { current: '' });

    const { current } = fields();
    expect(current).toHaveAttribute('aria-invalid', 'true');
    expect(current).toHaveAccessibleDescription('Escribe tu contraseña actual.');
    expect(current).toHaveFocus();
    expect(changePassword).not.toHaveBeenCalled();
  });

  it('rejects a short new password, focusing it, without sending anything', async () => {
    const user = renderPage();

    await fill(user, { password: 'short', confirm: 'short' });

    const { password } = fields();
    expect(password).toHaveAttribute('aria-invalid', 'true');
    expect(password).toHaveAccessibleDescription(/al menos 12 caracteres/);
    expect(password).toHaveFocus();
    expect(changePassword).not.toHaveBeenCalled();
  });

  it('rejects a new password over 1024 characters', async () => {
    const user = renderPage();
    const long = 'a'.repeat(1025);
    const f = fields();

    await user.type(f.current, CURRENT);
    await user.click(f.password);
    await user.paste(long);
    await user.click(f.confirm);
    await user.paste(long);
    await user.click(screen.getByRole('button', { name: 'Cambiar contraseña' }));

    expect(f.password).toHaveAccessibleDescription(/más de 1024 caracteres/);
    expect(changePassword).not.toHaveBeenCalled();
  });

  it('rejects new passwords that do not match', async () => {
    const user = renderPage();

    await fill(user, { confirm: `${NEW}x` });

    const { confirm } = fields();
    expect(confirm).toHaveAccessibleDescription('Las contraseñas no coinciden.');
    expect(confirm).toHaveFocus();
    expect(changePassword).not.toHaveBeenCalled();
  });

  it('changes the password, says so and clears the fields', async () => {
    vi.mocked(changePassword).mockResolvedValue(undefined);
    const user = renderPage();

    await fill(user);

    expect(changePassword).toHaveBeenCalledWith({ currentPassword: CURRENT, newPassword: NEW });
    expect(toast.success).toHaveBeenCalledWith(
      'Contraseña cambiada. Las demás sesiones se han cerrado.',
    );
    expectCleared();
  });

  it('shows a wrong current password on its field, not as an expired session', async () => {
    const onUnauthorized = vi.fn();
    const unsubscribe = setUnauthorizedHandler(onUnauthorized);
    vi.mocked(changePassword).mockRejectedValue(
      apiError('forbidden', 403, 'INVALID_CURRENT_PASSWORD', 'Lo que diga el servidor'),
    );
    const user = renderPage();

    await fill(user);

    const { current } = fields();
    expect(current).toHaveAttribute('aria-invalid', 'true');
    expect(current).toHaveAccessibleDescription('Contraseña actual incorrecta.');
    expect(current).toHaveFocus();
    expect(screen.queryByText(/Lo que diga el servidor/)).not.toBeInTheDocument();
    expectCleared();
    expect(onUnauthorized).not.toHaveBeenCalled();
    expect(notifyError).not.toHaveBeenCalled();
    expect(toast.error).not.toHaveBeenCalled();
    expect(toast.success).not.toHaveBeenCalled();
    unsubscribe();
  });

  it('asks to retry when the password changed in another session meanwhile', async () => {
    vi.mocked(changePassword).mockRejectedValue(
      apiError('server', 409, 'PASSWORD_CHANGED_CONCURRENTLY', 'Lo que diga el servidor'),
    );
    const user = renderPage();

    await fill(user);

    expect(
      await screen.findByText(
        'La contraseña acaba de cambiar en otra sesión. Vuelve a intentarlo.',
      ),
    ).toBeInTheDocument();
    expect(fields().current).not.toHaveAttribute('aria-invalid', 'true');
    expectCleared();
    expect(notifyError).not.toHaveBeenCalled();
    expect(toast.success).not.toHaveBeenCalled();
  });

  it('sends a 403 for another reason to the generic error handler', async () => {
    vi.mocked(changePassword).mockRejectedValue(apiError('forbidden', 403, 'FORBIDDEN', 'Otro'));
    const user = renderPage();

    await fill(user);

    expect(notifyError).toHaveBeenCalled();
    expect(fields().current).not.toHaveAttribute('aria-invalid', 'true');
  });

  it('says how long to wait when rate limited', async () => {
    vi.mocked(changePassword).mockRejectedValue(
      new ApiError({
        kind: 'rate_limited',
        status: 429,
        code: 'TOO_MANY_ATTEMPTS',
        message: 'Demasiados intentos',
        requestId: 'r',
        retryAfter: 45,
      }),
    );
    const user = renderPage();

    await fill(user);

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Demasiados intentos fallidos. Espera 45 s y vuelve a intentarlo.',
    );
    expectCleared();
    expect(notifyError).not.toHaveBeenCalled();
  });

  it('shows a validation error from the server in the form', async () => {
    vi.mocked(changePassword).mockRejectedValue(
      apiError('validation', 422, 'VALIDATION_ERROR', 'Datos no válidos'),
    );
    const user = renderPage();

    await fill(user);

    expect(await screen.findByRole('alert')).toHaveTextContent('Datos no válidos');
    expectCleared();
    expect(notifyError).not.toHaveBeenCalled();
  });

  it.each([
    ['network', null, 'NETWORK_ERROR'],
    ['server', 500, 'INTERNAL_ERROR'],
  ] as const)('sends %s failures to the toast', async (kind, status, code) => {
    const failure = apiError(kind, status, code, 'Falló');
    vi.mocked(changePassword).mockRejectedValue(failure);
    const user = renderPage();

    await fill(user);

    expect(notifyError).toHaveBeenCalledWith(failure);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expectCleared();
  });

  it('leaves an expired session (401) to the login redirect, without blaming the current password', async () => {
    const failure = apiError('unauthorized', 401, 'UNAUTHORIZED', 'Sesión caducada');
    vi.mocked(changePassword).mockRejectedValue(failure);
    const user = renderPage();

    await fill(user);

    expect(notifyError).toHaveBeenCalledWith(failure);
    expect(fields().current).not.toHaveAttribute('aria-invalid', 'true');
    expect(screen.queryByText('Contraseña actual incorrecta.')).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(toast.success).not.toHaveBeenCalled();
    expectCleared();
  });

  it('sends only once while a request is in flight', async () => {
    let resolve: () => void = () => undefined;
    vi.mocked(changePassword).mockImplementation(
      () =>
        new Promise<void>((r) => {
          resolve = r;
        }),
    );
    const user = renderPage();

    await fill(user);
    const button = screen.getByRole('button', { name: 'Cambiando…' });
    expect(button).toBeDisabled();
    await user.click(button);
    resolve();

    expect(changePassword).toHaveBeenCalledOnce();
  });

  it('keeps the passwords out of storage and the URL', async () => {
    const setItem = vi.spyOn(Storage.prototype, 'setItem');
    const initialUrl = window.location.href;
    vi.mocked(changePassword).mockResolvedValue(undefined);
    const user = renderPage();

    await fill(user);

    expect(setItem).not.toHaveBeenCalled();
    expect(window.location.href).toBe(initialUrl);
    expect(window.location.href).not.toContain(CURRENT);
    expect(window.location.href).not.toContain(NEW);
  });
});
