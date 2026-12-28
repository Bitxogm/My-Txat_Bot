import { Toaster } from '@/components/ui/sonner';
import { AuthPages } from '@/features/auth/auth-pages';
import { OfflineScreen } from '@/features/auth/offline-screen';
import { RecoveryCodeScreen } from '@/features/auth/recovery-code';
import { useAuth } from '@/features/auth/use-auth';
import { ChatPage } from '@/features/chat/chat-page';
import { useTheme } from '@/lib/theme';
import { PwaUpdater } from '@/pwa/pwa-updater';

export default function App() {
  const { state, signIn, signUp, recover, codeSaved, signOut, retry } = useAuth();
  const { theme } = useTheme();

  return (
    <>
      {state.status === 'checking' ? (
        <main className="flex min-h-svh items-center justify-center" aria-busy="true">
          <span className="text-muted-foreground text-sm">Cargando…</span>
        </main>
      ) : state.status === 'offline' ? (
        <OfflineScreen onRetry={retry} />
      ) : state.status === 'anonymous' ? (
        <AuthPages
          hasAccounts={state.hasAccounts}
          signIn={signIn}
          signUp={signUp}
          recover={recover}
        />
      ) : state.status === 'recovery-code' ? (
        <RecoveryCodeScreen username={state.username} code={state.code} onDone={codeSaved} />
      ) : (
        // The key: nothing of a user stays on the page for the next one.
        <ChatPage key={state.username} username={state.username} onLogout={() => void signOut()} />
      )}
      <Toaster theme={theme} richColors closeButton />
      <PwaUpdater />
    </>
  );
}
