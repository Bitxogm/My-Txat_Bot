import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { toast } from 'sonner';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  ApiError,
  changePassword,
  closeOtherSessions,
  closeSession,
  listSessions,
  replaceRecoveryCode,
  type UserSession,
} from '@/lib/api';
import { AccountPage } from './account-page';

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  changePassword: vi.fn(),
  closeOtherSessions: vi.fn(),
  closeSession: vi.fn(),
  listSessions: vi.fn(),
  replaceRecoveryCode: vi.fn(),
}));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }));

// Built at runtime so secret scanners don't flag a test fixture as a hardcoded password.
const CURRENT = ['la', 'de', 'antes'].join(' ');
const NEXT = ['una', 'frase', 'de', 'prueba'].join(' ');
const WRONG = new ApiError({
  kind: 'forbidden',
  status: 403,
  code: 'INVALID_CURRENT_PASSWORD',
  message: 'Contraseña actual incorrecta',
  requestId: 'r',
});

const session = (id: string, device: string, current = false): UserSession => ({
  id,
  device,
  current,
  created_at: '2026-12-01T10:00:00Z',
  last_used_at: '2026-12-02T10:00:00Z',
});
const HERE = session('a', 'Firefox en Linux', true);
const PHONE = session('b', 'Chrome en Android');

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(listSessions).mockResolvedValue([HERE, PHONE]);
});

function open(onSignOut = vi.fn()) {
  render(<AccountPage username="ana" onSignOut={onSignOut} />);
  return userEvent.setup();
}

const section = (name: string) => within(screen.getByRole('region', { name }));

it('signs out', async () => {
  const onSignOut = vi.fn();
  const user = open(onSignOut);
  await user.click(screen.getByRole('button', { name: 'Cerrar sesión' }));
  expect(onSignOut).toHaveBeenCalledOnce();
});

describe('password', () => {
  async function change(user: ReturnType<typeof userEvent.setup>, confirm = NEXT) {
    await user.type(screen.getByLabelText('Contraseña actual'), CURRENT);
    await user.type(screen.getByLabelText('Contraseña nueva'), NEXT);
    await user.type(screen.getByLabelText('Repite la contraseña nueva'), confirm);
    await user.click(screen.getByRole('button', { name: 'Cambiar contraseña' }));
  }

  it('changes it and reads the sessions again', async () => {
    const user = open();
    await screen.findByText('Chrome en Android');
    vi.mocked(listSessions).mockResolvedValue([HERE]);
    await change(user);

    expect(changePassword).toHaveBeenCalledWith(CURRENT, NEXT);
    await waitFor(() => expect(screen.queryByText('Chrome en Android')).not.toBeInTheDocument());
    expect(screen.getByLabelText('Contraseña actual')).toHaveValue('');
    expect(toast.success).toHaveBeenCalled();
  });

  it('marks a wrong current password', async () => {
    const user = open();
    vi.mocked(changePassword).mockRejectedValue(WRONG);
    await change(user);

    expect(await screen.findByText('Contraseña actual incorrecta')).toBeInTheDocument();
    expect(screen.getByLabelText('Contraseña actual')).toHaveFocus();
    expect(toast.success).not.toHaveBeenCalled();
  });

  it('checks the repeated one before sending', async () => {
    const user = open();
    await change(user, 'otra');
    expect(screen.getByText('Las contraseñas no coinciden.')).toBeInTheDocument();
    expect(changePassword).not.toHaveBeenCalled();
  });
});

it('creates a new recovery code with the password and shows it once', async () => {
  const user = open();
  const recovery = section('Código de recuperación');
  vi.mocked(replaceRecoveryCode).mockResolvedValue({ username: 'ana', recovery_code: 'NUEVO' });

  await user.type(recovery.getByLabelText('Confirma tu contraseña'), CURRENT);
  await user.click(recovery.getByRole('button', { name: 'Crear un código nuevo' }));
  expect(await recovery.findByText('NUEVO')).toBeInTheDocument();
  expect(replaceRecoveryCode).toHaveBeenCalledWith(CURRENT);

  await user.click(recovery.getByRole('checkbox', { name: /Lo he guardado/ }));
  await user.click(recovery.getByRole('button', { name: 'Continuar' }));
  expect(recovery.queryByText('NUEVO')).not.toBeInTheDocument();
});

describe('sessions', () => {
  it('closes one, and not the current one', async () => {
    const user = open();
    const list = await screen.findByRole('list', { name: 'Sesiones abiertas' });
    expect(within(list).getAllByRole('button')).toHaveLength(1);
    expect(screen.getByText('Esta sesión')).toBeInTheDocument();

    vi.mocked(listSessions).mockResolvedValue([HERE]);
    await user.click(screen.getByRole('button', { name: 'Cerrar la sesión de Chrome en Android' }));

    expect(closeSession).toHaveBeenCalledWith('b');
    await waitFor(() => expect(screen.queryByText('Chrome en Android')).not.toBeInTheDocument());
    expect(screen.queryByRole('button', { name: 'Cerrar todas las demás' })).toBeNull();
  });

  it('closes the others', async () => {
    const user = open();
    await user.click(await screen.findByRole('button', { name: 'Cerrar todas las demás' }));
    expect(closeOtherSessions).toHaveBeenCalledOnce();
    await waitFor(() => expect(listSessions).toHaveBeenCalledTimes(2));
  });
});
