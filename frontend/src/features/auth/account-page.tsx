import { useEffect, useState, type ReactNode } from 'react';
import { LogOutIcon } from 'lucide-react';
import { toast } from 'sonner';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  ApiError,
  changePassword,
  closeOtherSessions,
  closeSession,
  isAbortError,
  listSessions,
  replaceRecoveryCode,
  type UserSession,
} from '@/lib/api';
import { notifyError } from '@/lib/notify-error';
import { FormError } from './auth-card';
import { RecoveryCode } from './recovery-code';
import { confirmError, newPasswordError, PASSWORD_MIN } from './rules';
import { TextField } from './text-field';
import { useSecretForm } from './use-secret-form';

interface AccountPageProps {
  username: string;
  onSignOut: () => void;
}

/** The account in the settings: password, recovery code, open sessions and sign out. */
export function AccountPage({ username, onSignOut }: AccountPageProps) {
  // Changing the password closes the other sessions: the list is read again.
  const [passwordChanges, setPasswordChanges] = useState(0);
  return (
    <div className="flex-1 overflow-y-auto">
      <div className="mx-auto flex w-full max-w-3xl flex-col gap-4 px-4 py-6">
        <div className="flex items-start justify-between gap-4">
          <div className="min-w-0">
            <h2 className="font-heading text-lg font-semibold">Cuenta</h2>
            <p className="text-muted-foreground text-sm break-words">
              Has entrado como <strong className="text-foreground">{username}</strong>.
            </p>
          </div>
          <Button variant="outline" onClick={onSignOut}>
            <LogOutIcon />
            Cerrar sesión
          </Button>
        </div>
        <PasswordSection
          username={username}
          onChanged={() => setPasswordChanges((count) => count + 1)}
        />
        <RecoverySection />
        <SessionsSection key={passwordChanges} />
      </div>
    </div>
  );
}

function Section({
  id,
  title,
  help,
  children,
}: Record<'id' | 'title' | 'help', string> & {
  children: ReactNode;
}) {
  return (
    <section aria-labelledby={id} className="rounded-lg border p-4">
      <h3 id={id} className="mb-1 text-sm font-medium">
        {title}
      </h3>
      <p className="text-muted-foreground mb-4 text-xs">{help}</p>
      {children}
    </section>
  );
}

function PasswordSection({ username, onChanged }: { username: string; onChanged: () => void }) {
  const [current, setCurrent] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const form = useSecretForm<'current' | 'password' | 'confirm'>({
    validate: () => ({
      current: current ? undefined : 'Escribe tu contraseña actual.',
      password: newPasswordError(password),
      confirm: confirmError(password, confirm),
    }),
    submit: async () => {
      await changePassword(current, password);
      toast.success('Contraseña cambiada. Las demás sesiones se han cerrado.');
      onChanged();
    },
    clearSecrets: () => {
      setCurrent('');
      setPassword('');
      setConfirm('');
    },
    fieldOf: (code) => (code === 'INVALID_CURRENT_PASSWORD' ? 'current' : undefined),
  });

  return (
    <Section
      id="account-password"
      title="Cambiar contraseña"
      help="Esta sesión sigue abierta; las demás (otros navegadores, el móvil) se cierran."
    >
      {/* method="post" so nothing ends up in the URL if the JS handler ever fails. */}
      <form
        method="post"
        onSubmit={form.onSubmit}
        className="flex max-w-sm flex-col gap-4"
        noValidate
      >
        {/* Lets password managers tie the new password to this user. */}
        <input
          type="text"
          name="username"
          autoComplete="username"
          value={username}
          readOnly
          hidden
        />
        <TextField
          label="Contraseña actual"
          name="current"
          type="password"
          autoComplete="current-password"
          value={current}
          onChange={setCurrent}
          error={form.fieldErrors.current}
        />
        <TextField
          label="Contraseña nueva"
          name="password"
          type="password"
          autoComplete="new-password"
          value={password}
          onChange={setPassword}
          help={`Al menos ${PASSWORD_MIN} caracteres.`}
          error={form.fieldErrors.password}
        />
        <TextField
          label="Repite la contraseña nueva"
          name="confirm"
          type="password"
          autoComplete="new-password"
          value={confirm}
          onChange={setConfirm}
          error={form.fieldErrors.confirm}
        />
        <FormError message={form.formError} />
        <Button type="submit" disabled={form.submitting} className="self-start">
          {form.submitting ? 'Cambiando…' : 'Cambiar contraseña'}
        </Button>
      </form>
    </Section>
  );
}

function RecoverySection() {
  const [current, setCurrent] = useState('');
  const [issued, setIssued] = useState<{ username: string; code: string } | null>(null);
  const form = useSecretForm<'current'>({
    validate: () => ({ current: current ? undefined : 'Escribe tu contraseña actual.' }),
    submit: async () => {
      const account = await replaceRecoveryCode(current);
      setIssued({ username: account.username, code: account.recovery_code });
    },
    clearSecrets: () => setCurrent(''),
    fieldOf: (code) => (code === 'INVALID_CURRENT_PASSWORD' ? 'current' : undefined),
  });

  return (
    <Section
      id="account-recovery"
      title="Código de recuperación"
      help="Para entrar si olvidas la contraseña. Al crear uno nuevo, el anterior deja de servir."
    >
      <div className="max-w-sm">
        {issued ? (
          <RecoveryCode {...issued} onDone={() => setIssued(null)} />
        ) : (
          <form
            method="post"
            onSubmit={form.onSubmit}
            className="flex flex-col gap-4"
            noValidate
            aria-labelledby="account-recovery"
          >
            <TextField
              label="Confirma tu contraseña"
              name="current"
              type="password"
              autoComplete="current-password"
              value={current}
              onChange={setCurrent}
              error={form.fieldErrors.current}
            />
            <FormError message={form.formError} />
            <Button
              type="submit"
              variant="outline"
              disabled={form.submitting}
              className="self-start"
            >
              {form.submitting ? 'Creando…' : 'Crear un código nuevo'}
            </Button>
          </form>
        )}
      </div>
    </Section>
  );
}

const DATE = new Intl.DateTimeFormat('es', { dateStyle: 'medium', timeStyle: 'short' });

function SessionsSection() {
  const [sessions, setSessions] = useState<UserSession[] | null>(null);
  const [busy, setBusy] = useState(false);

  // Each value is one reading of the list.
  const [reading, setReading] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    listSessions(controller.signal)
      .then(setSessions)
      .catch((error: unknown) => {
        if (!isAbortError(error)) notifyError(error);
      });
    return () => controller.abort();
  }, [reading]);

  async function close(action: () => Promise<void>, message: string) {
    setBusy(true);
    try {
      await action();
      toast.success(message);
    } catch (error) {
      // Already closed from somewhere else: what the user wanted.
      if (!(error instanceof ApiError && error.kind === 'not_found')) notifyError(error);
    }
    setReading((count) => count + 1);
    setBusy(false);
  }

  return (
    <Section
      id="account-sessions"
      title="Sesiones abiertas"
      help="Los navegadores donde has entrado con tu cuenta. Cierra los que no reconozcas."
    >
      {sessions === null ? (
        <p className="text-muted-foreground text-sm">Cargando…</p>
      ) : (
        <ul className="flex flex-col divide-y" aria-labelledby="account-sessions">
          {sessions.map((session) => (
            <li key={session.id} className="flex items-center justify-between gap-4 py-2">
              <div className="min-w-0">
                <p className="flex flex-wrap items-center gap-2 text-sm">
                  {session.device}
                  {session.current && <Badge variant="secondary">Esta sesión</Badge>}
                </p>
                <p className="text-muted-foreground text-xs">
                  Último uso: {DATE.format(new Date(session.last_used_at))}
                </p>
              </div>
              {!session.current && (
                <Button
                  variant="outline"
                  size="sm"
                  disabled={busy}
                  aria-label={`Cerrar la sesión de ${session.device}`}
                  onClick={() => void close(() => closeSession(session.id), 'Sesión cerrada.')}
                >
                  Cerrar
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
      {sessions !== null && sessions.length > 1 && (
        <Button
          variant="outline"
          size="sm"
          className="mt-3"
          disabled={busy}
          onClick={() => void close(closeOtherSessions, 'Las demás sesiones se han cerrado.')}
        >
          Cerrar todas las demás
        </Button>
      )}
    </Section>
  );
}
