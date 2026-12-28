import { useState } from 'react';
import { Button } from '@/components/ui/button';
import { AuthCard, FormError } from './auth-card';
import { confirmError, newPasswordError, PASSWORD_MIN } from './rules';
import { TextField } from './text-field';
import { useSecretForm } from './use-secret-form';

interface RecoverPageProps {
  onRecover: (username: string, code: string, password: string) => Promise<void>;
  onSignIn: () => void;
}

/** A forgotten password: the recovery code given when signing up sets a new one. */
export function RecoverPage({ onRecover, onSignIn }: RecoverPageProps) {
  const [username, setUsername] = useState('');
  const [code, setCode] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const form = useSecretForm<'username' | 'code' | 'password' | 'confirm'>({
    validate: () => ({
      username: username ? undefined : 'Escribe tu usuario.',
      code: code.trim() ? undefined : 'Escribe el código de recuperación.',
      password: newPasswordError(password),
      confirm: confirmError(password, confirm),
    }),
    submit: () => onRecover(username, code, password),
    clearSecrets: () => {
      setCode('');
      setPassword('');
      setConfirm('');
    },
  });

  return (
    <AuthCard
      title="Recuperar la cuenta"
      description="Usa el código de recuperación que guardaste al registrarte."
    >
      {/* method="post" so nothing ends up in the URL if the JS handler ever fails. */}
      <form method="post" onSubmit={form.onSubmit} className="flex flex-col gap-4" noValidate>
        <TextField
          label="Usuario"
          name="username"
          autoComplete="username"
          value={username}
          onChange={setUsername}
          error={form.fieldErrors.username}
          autoFocus
        />
        <TextField
          label="Código de recuperación"
          name="code"
          autoComplete="off"
          maxLength={100}
          value={code}
          onChange={setCode}
          help="Da igual si pones mayúsculas, guiones o espacios."
          error={form.fieldErrors.code}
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
        <Button type="submit" disabled={form.submitting}>
          {form.submitting ? 'Cambiando la contraseña…' : 'Cambiar la contraseña y entrar'}
        </Button>
      </form>
      <p className="mt-4 text-center text-sm">
        <Button type="button" variant="link" className="h-auto p-0" onClick={onSignIn}>
          Volver a iniciar sesión
        </Button>
      </p>
    </AuthCard>
  );
}
