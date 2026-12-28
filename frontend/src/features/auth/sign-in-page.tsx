import { useState } from 'react';
import { Button } from '@/components/ui/button';
import { AuthCard, FormError } from './auth-card';
import { RememberMe } from './remember-me';
import { TextField } from './text-field';
import { useSecretForm } from './use-secret-form';

interface SignInPageProps {
  onSignIn: (username: string, password: string, remember: boolean) => Promise<void>;
  onSignUp: () => void;
  onRecover: () => void;
}

/** Username and password. */
export function SignInPage({ onSignIn, onSignUp, onRecover }: SignInPageProps) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [remember, setRemember] = useState(false);
  const form = useSecretForm<'username' | 'password'>({
    validate: () => ({
      username: username ? undefined : 'Escribe tu usuario.',
      password: password ? undefined : 'Escribe tu contraseña.',
    }),
    submit: () => onSignIn(username, password, remember),
    clearSecrets: () => setPassword(''),
  });

  return (
    <AuthCard title="Iniciar sesión" description="Entra con tu usuario y tu contraseña.">
      {/* method="post" so credentials never end up in the URL if the JS handler ever fails. */}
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
          label="Contraseña"
          name="password"
          type="password"
          autoComplete="current-password"
          value={password}
          onChange={setPassword}
          error={form.fieldErrors.password}
        />
        <div className="flex items-center justify-between gap-2">
          <RememberMe checked={remember} onChange={setRemember} />
          <Button type="button" variant="link" className="h-auto p-0" onClick={onRecover}>
            He olvidado la contraseña
          </Button>
        </div>
        <FormError message={form.formError} />
        <Button type="submit" disabled={form.submitting}>
          {form.submitting ? 'Entrando…' : 'Entrar'}
        </Button>
      </form>
      <p className="text-muted-foreground mt-4 text-center text-sm">
        ¿No tienes cuenta?{' '}
        <Button type="button" variant="link" className="h-auto p-0" onClick={onSignUp}>
          Regístrate
        </Button>
      </p>
    </AuthCard>
  );
}
