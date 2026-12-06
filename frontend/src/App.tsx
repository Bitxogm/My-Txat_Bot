import { Toaster } from '@/components/ui/sonner';
import { LoginPage } from '@/features/auth/login-page';
import { OfflineScreen } from '@/features/auth/offline-screen';
import { SetupPage } from '@/features/auth/setup-page';
import { useAuth } from '@/features/auth/use-auth';
import { ChatPage } from '@/features/chat/chat-page';
import { useTheme } from '@/lib/theme';
import { PwaUpdater } from '@/pwa/pwa-updater';

export default function App() {
  const { state, login, setup, showLogin, logout, retry } = useAuth();
  const { theme } = useTheme();

  return (
    <>
      {state.status === 'checking' ? (
        <main className="flex min-h-svh items-center justify-center" aria-busy="true">
          <span className="text-muted-foreground text-sm">Cargando…</span>
        </main>
      ) : state.status === 'offline' ? (
        <OfflineScreen onRetry={retry} />
      ) : state.status === 'setup' ? (
        <SetupPage onSetup={setup} onAlreadyDone={showLogin} />
      ) : state.status === 'anonymous' ? (
        <LoginPage onLogin={login} />
      ) : (
        <ChatPage username={state.username} onLogout={() => void logout()} />
      )}
      <Toaster theme={theme} richColors closeButton />
      <PwaUpdater />
    </>
  );
}
