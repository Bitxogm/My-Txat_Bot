import { useState } from 'react';
import { RecoverPage } from './recover-page';
import { SignInPage } from './sign-in-page';
import { SignUpPage } from './sign-up-page';
import type { UseAuth } from './use-auth';

interface AuthPagesProps extends Pick<UseAuth, 'signIn' | 'signUp' | 'recover'> {
  hasAccounts: boolean;
}

/** What is shown without a session. Without accounts, it opens on the sign-up. */
export function AuthPages({ hasAccounts, signIn, signUp, recover }: AuthPagesProps) {
  const [page, setPage] = useState<'sign-in' | 'sign-up' | 'recover'>(
    hasAccounts ? 'sign-in' : 'sign-up',
  );
  const toSignIn = () => setPage('sign-in');

  if (page === 'sign-up')
    return <SignUpPage first={!hasAccounts} onSignUp={signUp} onSignIn={toSignIn} />;
  if (page === 'recover') return <RecoverPage onRecover={recover} onSignIn={toSignIn} />;
  return (
    <SignInPage
      onSignIn={signIn}
      onSignUp={() => setPage('sign-up')}
      onRecover={() => setPage('recover')}
    />
  );
}
