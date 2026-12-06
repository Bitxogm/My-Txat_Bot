import { useRef, useState, type FormEvent } from 'react';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { ApiError, changePassword } from '@/lib/api';
import { notifyError } from '@/lib/notify-error';

// Same limits as POST /api/auth/password (docs/specs/first-run-auth.md, "Límites de la entrada").
const PASSWORD_MIN = 12;
const PASSWORD_MAX = 1024;

type Field = 'current' | 'password' | 'confirm';
type FieldErrors = Partial<Record<Field, string>>;

const FIELD_ORDER: Field[] = ['current', 'password', 'confirm'];

/** Counted in code points, like the backend (Python `len`), not UTF-16 units. */
function length(value: string): number {
  return [...value].length;
}

function validate(current: string, password: string, confirm: string) {
  const errors: FieldErrors = {};
  if (!current) errors.current = 'Escribe tu contraseña actual.';
  else if (length(current) > PASSWORD_MAX)
    errors.current = `La contraseña no puede tener más de ${PASSWORD_MAX} caracteres.`;

  if (length(password) < PASSWORD_MIN)
    errors.password = `La contraseña debe tener al menos ${PASSWORD_MIN} caracteres.`;
  else if (length(password) > PASSWORD_MAX)
    errors.password = `La contraseña no puede tener más de ${PASSWORD_MAX} caracteres.`;

  if (confirm !== password) errors.confirm = 'Las contraseñas no coinciden.';
  return errors;
}

function waitText(seconds: number | null): string {
  if (seconds === null) return 'Espera unos minutos';
  if (seconds < 60) return `Espera ${seconds} s`;
  return `Espera ${Math.ceil(seconds / 60)} min`;
}

/** The account page: for now, only changing the password (ADR-026). */
export function AccountPage({ username }: { username: string }) {
  return (
    <div className="flex-1 overflow-y-auto">
      <div className="mx-auto flex w-full max-w-3xl flex-col gap-4 px-4 py-6">
        <div>
          <h2 className="font-heading text-lg font-semibold">Cuenta</h2>
          <p className="text-muted-foreground text-sm">El usuario de esta instalación.</p>
        </div>
        <ChangePasswordForm username={username} />
      </div>
    </div>
  );
}

function ChangePasswordForm({ username }: { username: string }) {
  // Only in memory, never in storage or the URL; cleared after every attempt.
  const [current, setCurrent] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  // A ref, not state: two submits in the same tick would both see a stale `submitting`.
  const inFlight = useRef(false);

  const currentRef = useRef<HTMLInputElement>(null);
  const passwordRef = useRef<HTMLInputElement>(null);
  const confirmRef = useRef<HTMLInputElement>(null);

  function showFieldErrors(errors: FieldErrors) {
    setFieldErrors(errors);
    const first = FIELD_ORDER.find((field) => errors[field]);
    const refs = { current: currentRef, password: passwordRef, confirm: confirmRef };
    if (first) refs[first].current?.focus();
  }

  function clearSecrets() {
    setCurrent('');
    setPassword('');
    setConfirm('');
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (inFlight.current) return;
    const errors = validate(current, password, confirm);
    setFormError(null);
    if (Object.keys(errors).length > 0) {
      showFieldErrors(errors);
      return;
    }
    setFieldErrors({});
    inFlight.current = true;
    setSubmitting(true);
    try {
      await changePassword({ currentPassword: current, newPassword: password });
      clearSecrets();
      toast.success('Contraseña cambiada. Las demás sesiones se han cerrado.');
    } catch (err) {
      clearSecrets();
      handleError(err);
    } finally {
      inFlight.current = false;
      setSubmitting(false);
    }
  }

  function handleError(err: unknown) {
    // 401 included: notifyError ignores it and the client already sends the user to the login.
    if (!(err instanceof ApiError) || err.status === null) {
      notifyError(err);
      return;
    }
    if (err.code === 'INVALID_CURRENT_PASSWORD') {
      showFieldErrors({ current: 'Contraseña actual incorrecta.' });
      return;
    }
    if (err.code === 'PASSWORD_CHANGED_CONCURRENTLY') {
      setFormError('La contraseña acaba de cambiar en otra sesión. Vuelve a intentarlo.');
      return;
    }
    if (err.kind === 'rate_limited') {
      setFormError(
        `Demasiados intentos fallidos. ${waitText(err.retryAfter)} y vuelve a intentarlo.`,
      );
      return;
    }
    if (err.kind === 'validation') {
      setFormError(err.message);
      return;
    }
    notifyError(err);
  }

  function describedBy(field: Field, ...extra: string[]): string | undefined {
    const ids = [...extra, ...(fieldErrors[field] ? [`account-${field}-error`] : [])];
    return ids.length > 0 ? ids.join(' ') : undefined;
  }

  function fieldError(field: Field) {
    const message = fieldErrors[field];
    return message ? (
      <p id={`account-${field}-error`} className="text-destructive text-sm">
        {message}
      </p>
    ) : null;
  }

  return (
    <section aria-labelledby="account-password" className="rounded-lg border p-4">
      <h3 id="account-password" className="mb-1 text-sm font-medium">
        Cambiar contraseña
      </h3>
      <p className="text-muted-foreground mb-4 text-xs">
        Esta sesión sigue abierta; las demás (otros navegadores, el móvil) se cierran.
      </p>
      {/* method="post" so nothing ends up in the URL if the JS handler ever fails. */}
      <form
        method="post"
        onSubmit={handleSubmit}
        className="flex max-w-sm flex-col gap-4"
        noValidate
      >
        <div className="flex flex-col gap-2">
          <Label htmlFor="account-username">Usuario</Label>
          {/* Lets password managers tie the new password to this user. */}
          <Input
            id="account-username"
            name="username"
            autoComplete="username"
            value={username}
            readOnly
          />
        </div>
        <div className="flex flex-col gap-2">
          <Label htmlFor="account-current">Contraseña actual</Label>
          <Input
            ref={currentRef}
            id="account-current"
            name="current-password"
            type="password"
            autoComplete="current-password"
            value={current}
            onChange={(event) => setCurrent(event.target.value)}
            required
            aria-invalid={fieldErrors.current !== undefined}
            aria-describedby={describedBy('current')}
          />
          {fieldError('current')}
        </div>
        <div className="flex flex-col gap-2">
          <Label htmlFor="account-password-new">Contraseña nueva</Label>
          <Input
            ref={passwordRef}
            id="account-password-new"
            name="new-password"
            type="password"
            autoComplete="new-password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            required
            aria-invalid={fieldErrors.password !== undefined}
            aria-describedby={describedBy('password', 'account-password-help')}
          />
          <p id="account-password-help" className="text-muted-foreground text-xs">
            Al menos {PASSWORD_MIN} caracteres.
          </p>
          {fieldError('password')}
        </div>
        <div className="flex flex-col gap-2">
          <Label htmlFor="account-confirm">Repite la contraseña nueva</Label>
          <Input
            ref={confirmRef}
            id="account-confirm"
            name="confirm"
            type="password"
            autoComplete="new-password"
            value={confirm}
            onChange={(event) => setConfirm(event.target.value)}
            required
            aria-invalid={fieldErrors.confirm !== undefined}
            aria-describedby={describedBy('confirm')}
          />
          {fieldError('confirm')}
        </div>
        {formError && (
          <p role="alert" className="text-destructive text-sm">
            {formError}
          </p>
        )}
        <Button type="submit" disabled={submitting} className="self-start">
          {submitting ? 'Cambiando…' : 'Cambiar contraseña'}
        </Button>
      </form>
    </section>
  );
}
