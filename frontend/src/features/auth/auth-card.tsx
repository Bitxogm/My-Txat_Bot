import type { ReactNode } from 'react';
import { ThemeToggle } from '@/components/theme-toggle';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';

interface AuthCardProps {
  title: string;
  description: string;
  children: ReactNode;
}

/** The frame of the screens outside the app: sign in, sign up and recover. */
export function AuthCard({ title, description, children }: AuthCardProps) {
  return (
    <main className="relative flex min-h-svh flex-col items-center justify-center gap-4 p-4">
      <ThemeToggle className="absolute top-3 right-3" />
      <p className="font-heading text-lg font-semibold">Txat_bot</p>
      <Card className="w-full max-w-sm">
        <CardHeader>
          <CardTitle>
            <h1 className="font-heading text-lg font-semibold">{title}</h1>
          </CardTitle>
          <CardDescription>{description}</CardDescription>
        </CardHeader>
        <CardContent>{children}</CardContent>
      </Card>
    </main>
  );
}

/** The error of a whole form. */
export function FormError({ message }: { message: string | null }) {
  if (!message) return null;
  return (
    <p role="alert" className="text-destructive text-sm">
      {message}
    </p>
  );
}
