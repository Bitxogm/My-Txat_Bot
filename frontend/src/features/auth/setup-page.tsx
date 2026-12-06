import { useRef, useState, type FormEvent } from 'react';
import { toast } from 'sonner';
import { ThemeToggle } from '@/components/theme-toggle';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { ApiError } from '@/lib/api';
import { notifyError } from '@/lib/notify-error';

// Same limits as POST /api/auth/setup (docs/specs/first-run-auth.md, "Límites de la entrada").
const CODE_MAX = 64;
const USERNAME_MAX = 100;
const PASSWORD_MIN = 12;
const PASSWORD_MAX = 1024;
// The backend burns the code after 5 failures; from this many on, say how to get a new one.
const BURN_HINT_AFTER = 2;

const ALREADY_DONE = 'El usuario ya existe. Inicia sesión.';

type Field = 'code' | 'username' | 'password' | 'confirm';
type FieldErrors = Partial<Record<Field, string>>;

const FIELD_ORDER: Field[] = ['code', 'username', 'password', 'confirm'];

interface SetupPageProps {
  onSetup: (code: string, username: string, password: string) => Promise<void>;
  /** The user already exists (409): go to the login. */
  onAlreadyDone: () => void;
}

/** Counted in code points, like the backend (Python `len`), not UTF-16 units. */
function length(value: string): number {
  return [...value].length;
}

function validate(code: string, username: string, password: string, confirm: string) {
  const errors: FieldErrors = {};
  if (!code) errors.code = 'Pega el código de los logs del backend.';
  else if (length(code) > CODE_MAX)
    errors.code = `El código no puede tener más de ${CODE_MAX} caracteres.`;

  if (!username) errors.username = 'Escribe un nombre de usuario.';
  else if (username !== username.trim())
    errors.username = 'El usuario no puede empezar ni terminar con espacios.';
  else if (length(username) > USERNAME_MAX)
    errors.username = `El usuario no puede tener más de ${USERNAME_MAX} caracteres.`;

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

/** First-run setup (ADR-026): creates the only user with the one-time code from the logs. */
export function SetupPage({ onSetup, onAlreadyDone }: SetupPageProps) {
  // Only in memory, never in storage or the URL; code and passwords are cleared on every failure.
  const [code, setCode] = useState('');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  // A ref, not state: two submits in the same tick would both see a stale `submitting`.
  const inFlight = useRef(false);
  const codeFailures = useRef(0);

  const codeRef = useRef<HTMLInputElement>(null);
  const usernameRef = useRef<HTMLInputElement>(null);
  const passwordRef = useRef<HTMLInputElement>(null);
  const confirmRef = useRef<HTMLInputElement>(null);

  function showFieldErrors(errors: FieldErrors) {
    setFieldErrors(errors);
    const first = FIELD_ORDER.find((field) => errors[field]);
    const refs = {
      code: codeRef,
      username: usernameRef,
      password: passwordRef,
      confirm: confirmRef,
    };
    if (first) refs[first].current?.focus();
  }

  function clearSecrets() {
    setCode('');
    setPassword('');
    setConfirm('');
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (inFlight.current) return;
    // Pasting from a terminal can drag spaces or a newline along; the code never has any.
    const trimmedCode = code.trim();
    const errors = validate(trimmedCode, username, password, confirm);
    setFormError(null);
    if (Object.keys(errors).length > 0) {
      showFieldErrors(errors);
      return;
    }
    setFieldErrors({});
    inFlight.current = true;
    setSubmitting(true);
    try {
      await onSetup(trimmedCode, username, password);
      clearSecrets();
    } catch (err) {
      clearSecrets();
      handleError(err);
    } finally {
      inFlight.current = false;
      setSubmitting(false);
    }
  }

  function handleError(err: unknown) {
    if (!(err instanceof ApiError) || err.status === null) {
      notifyError(err);
      return;
    }
    if (err.status === 403) {
      codeFailures.current += 1;
      const hint =
        codeFailures.current >= BURN_HINT_AFTER
          ? ' Tras 5 intentos fallidos el código deja de valer: reinicia el backend (docker compose restart backend) y usa el nuevo.'
          : '';
      showFieldErrors({ code: `Código incorrecto.${hint}` });
      return;
    }
    if (err.status === 409) {
      toast.info(ALREADY_DONE);
      onAlreadyDone();
      return;
    }
    if (err.kind === 'rate_limited') {
      setFormError(
        `Demasiados intentos fallidos. ${waitText(err.retryAfter)} y vuelve a intentarlo.`,
      );
      return;
    }
    setFormError(err.message);
  }

  function describedBy(field: Field, ...extra: string[]): string | undefined {
    const ids = [...extra, ...(fieldErrors[field] ? [`setup-${field}-error`] : [])];
    return ids.length > 0 ? ids.join(' ') : undefined;
  }

  function fieldError(field: Field) {
    const message = fieldErrors[field];
    return message ? (
      <p id={`setup-${field}-error`} className="text-destructive text-sm">
        {message}
      </p>
    ) : null;
  }

  return (
    <main className="relative flex min-h-svh items-center justify-center p-4">
      <ThemeToggle className="absolute top-3 right-3" />
      <Card className="w-full max-w-sm">
        <CardHeader>
          <CardTitle>
            <h1 className="font-heading text-lg font-semibold">Crear usuario y contraseña</h1>
          </CardTitle>
          <CardDescription>
            Primer arranque de Txat_bot: crea el único usuario de esta instalación.
          </CardDescription>
        </CardHeader>
        <CardContent>
          {/* method="post" so nothing ends up in the URL if the JS handler ever fails. */}
          <form method="post" onSubmit={handleSubmit} className="flex flex-col gap-4" noValidate>
            <div className="flex flex-col gap-2">
              <Label htmlFor="setup-code">Código de configuración</Label>
              <Input
                ref={codeRef}
                id="setup-code"
                name="code"
                autoComplete="one-time-code"
                autoCapitalize="none"
                spellCheck={false}
                value={code}
                onChange={(event) => setCode(event.target.value)}
                required
                autoFocus
                aria-invalid={fieldErrors.code !== undefined}
                aria-describedby={describedBy('code', 'setup-code-help')}
              />
              <p id="setup-code-help" className="text-muted-foreground text-xs">
                Lo encontrarás en los logs del backend: <code>docker compose logs backend</code>,
                línea <code>SETUP CODE</code>.
              </p>
              {fieldError('code')}
            </div>
            <div className="flex flex-col gap-2">
              <Label htmlFor="setup-username">Usuario</Label>
              <Input
                ref={usernameRef}
                id="setup-username"
                name="username"
                autoComplete="username"
                autoCapitalize="none"
                spellCheck={false}
                value={username}
                onChange={(event) => setUsername(event.target.value)}
                required
                aria-invalid={fieldErrors.username !== undefined}
                aria-describedby={describedBy('username')}
              />
              {fieldError('username')}
            </div>
            <div className="flex flex-col gap-2">
              <Label htmlFor="setup-password">Contraseña</Label>
              <Input
                ref={passwordRef}
                id="setup-password"
                name="password"
                type="password"
                autoComplete="new-password"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                required
                aria-invalid={fieldErrors.password !== undefined}
                aria-describedby={describedBy('password', 'setup-password-help')}
              />
              <p id="setup-password-help" className="text-muted-foreground text-xs">
                Al menos {PASSWORD_MIN} caracteres.
              </p>
              {fieldError('password')}
            </div>
            <div className="flex flex-col gap-2">
              <Label htmlFor="setup-confirm">Repite la contraseña</Label>
              <Input
                ref={confirmRef}
                id="setup-confirm"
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
              <p id="setup-error" role="alert" className="text-destructive text-sm">
                {formError}
              </p>
            )}
            <Button type="submit" disabled={submitting}>
              {submitting ? 'Creando…' : 'Crear y entrar'}
            </Button>
          </form>
        </CardContent>
      </Card>
    </main>
  );
}
