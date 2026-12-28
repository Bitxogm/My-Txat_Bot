import { useState } from 'react';
import { Button } from '@/components/ui/button';
import { AuthCard, FormError } from './auth-card';
import { RememberMe } from './remember-me';
import {
  confirmError,
  newPasswordError,
  PASSWORD_MIN,
  usernameError,
  USERNAME_MAX,
  USERNAME_MIN,
} from './rules';
import { TextField } from './text-field';
import { useSecretForm } from './use-secret-form';

interface SignUpPageProps {
  /** Nobody has signed up yet: this account will be the owner's. */
  first: boolean;
  onSignUp: (username: string, password: string, remember: boolean) => Promise<void>;
  onSignIn: () => void;
}

/** A new account: username, password and the password again. */
export function SignUpPage({ first, onSignUp, onSignIn }: SignUpPageProps) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [remember, setRemember] = useState(false);
  const form = useSecretForm<'username' | 'password' | 'confirm'>({
    validate: () => ({
      username: usernameError(username),
      password: newPasswordError(password),
      confirm: confirmError(password, confirm),
    }),
    submit: () => onSignUp(username, password, remember),
    clearSecrets: () => {
      setPassword('');
      setConfirm('');
    },
    fieldOf: (code) => (code === 'USERNAME_TAKEN' ? 'username' : undefined),
  });

  return (
    <AuthCard title="Crear cuenta" description="Elige un usuario y una contraseña.">
      {first && (
        <p className="bg-muted mb-4 rounded-lg p-3 text-sm">
          Aún no hay ninguna cuenta. La primera se queda con las conversaciones, la memoria y los
          ajustes que ya hubiera en esta instalación.
        </p>
      )}
      {/* method="post" so credentials never end up in the URL if the JS handler ever fails. */}
      <form method="post" onSubmit={form.onSubmit} className="flex flex-col gap-4" noValidate>
        <TextField
          label="Usuario"
          name="username"
          autoComplete="username"
          value={username}
          onChange={setUsername}
          help={`De ${USERNAME_MIN} a ${USERNAME_MAX} letras, números, puntos o guiones.`}
          error={form.fieldErrors.username}
          autoFocus
        />
        <TextField
          label="Contraseña"
          name="password"
          type="password"
          autoComplete="new-password"
          value={password}
          onChange={setPassword}
          help={`Al menos ${PASSWORD_MIN} caracteres. Una frase larga sirve.`}
          error={form.fieldErrors.password}
        />
        <TextField
          label="Repite la contraseña"
          name="confirm"
          type="password"
          autoComplete="new-password"
          value={confirm}
          onChange={setConfirm}
          error={form.fieldErrors.confirm}
        />
        <RememberMe checked={remember} onChange={setRemember} />
        <FormError message={form.formError} />
        <Button type="submit" disabled={form.submitting}>
          {form.submitting ? 'Creando la cuenta…' : 'Crear cuenta'}
        </Button>
      </form>
      <p className="text-muted-foreground mt-4 text-center text-sm">
        ¿Ya tienes cuenta?{' '}
        <Button type="button" variant="link" className="h-auto p-0" onClick={onSignIn}>
          Inicia sesión
        </Button>
      </p>
    </AuthCard>
  );
}
