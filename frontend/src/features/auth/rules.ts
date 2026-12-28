import { ApiError } from '@/lib/api';

// Same limits as the backend (app/domain/user.py, docs/specs/user-accounts.md).
export const USERNAME_MIN = 3;
export const USERNAME_MAX = 32;
export const PASSWORD_MIN = 12;
export const PASSWORD_MAX = 1024;

/** Counted in code points, like the backend (Python `len`), not UTF-16 units. */
function length(value: string): number {
  return [...value].length;
}

/** What is wrong with the name of a new account, or undefined. */
export function usernameError(username: string): string | undefined {
  const name = username.normalize('NFC');
  if (!name) return 'Escribe un nombre de usuario.';
  if (length(name) < USERNAME_MIN || length(name) > USERNAME_MAX)
    return `El usuario debe tener entre ${USERNAME_MIN} y ${USERNAME_MAX} caracteres.`;
  if (!/^[\p{L}\p{M}\p{N}_.-]+$/u.test(name))
    return 'El usuario solo puede tener letras, números, puntos y guiones, sin espacios.';
}

/** What is wrong with a new password, or undefined. */
export function newPasswordError(password: string): string | undefined {
  if (length(password) < PASSWORD_MIN)
    return `La contraseña debe tener al menos ${PASSWORD_MIN} caracteres.`;
  if (length(password) > PASSWORD_MAX)
    return `La contraseña no puede tener más de ${PASSWORD_MAX} caracteres.`;
}

/** What is wrong with the repeated password, or undefined. */
export function confirmError(password: string, confirm: string): string | undefined {
  if (confirm !== password) return 'Las contraseñas no coinciden.';
}

function waitText(seconds: number | null): string {
  if (seconds === null) return 'Espera unos minutos';
  if (seconds < 60) return `Espera ${seconds} s`;
  return `Espera ${Math.ceil(seconds / 60)} min`;
}

/**
 * The message of a server answer, to show in the form. Null for what belongs elsewhere: no
 * network, a server failure or an ended session (toast and sign-in screen).
 */
export function formMessage(error: unknown): string | null {
  if (!(error instanceof ApiError) || error.status === null || error.kind === 'server') return null;
  if (error.kind === 'unauthorized' && error.code !== 'INVALID_CREDENTIALS') return null;
  if (error.code === 'TOO_MANY_ATTEMPTS')
    return `Demasiados intentos fallidos. ${waitText(error.retryAfter)} y vuelve a intentarlo.`;
  if (error.code === 'TOO_MANY_SIGN_UPS')
    return `Se han creado demasiadas cuentas seguidas. ${waitText(error.retryAfter)}.`;
  return error.message;
}
