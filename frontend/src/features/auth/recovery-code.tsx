import { useState } from 'react';
import { CopyIcon, DownloadIcon } from 'lucide-react';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { Label } from '@/components/ui/label';
import { copyText } from '@/lib/clipboard';
import { AuthCard } from './auth-card';

interface RecoveryCodeProps {
  username: string;
  code: string;
  /** The user says it is saved. The code isn't shown again. */
  onDone: () => void;
}

function download(username: string, code: string) {
  const text = `Txat_bot\nUsuario: ${username}\nCódigo de recuperación: ${code}\n`;
  const url = URL.createObjectURL(new Blob([text], { type: 'text/plain' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = 'txatbot-codigo-de-recuperacion.txt';
  link.click();
  URL.revokeObjectURL(url);
}

/** A new recovery code, to copy or download, until the user says it is saved. */
export function RecoveryCode({ username, code, onDone }: RecoveryCodeProps) {
  const [saved, setSaved] = useState(false);

  async function copy() {
    try {
      await copyText(code);
      toast.success('Código copiado.');
    } catch {
      toast.error('No se ha podido copiar. Selecciónalo y cópialo a mano.');
    }
  }

  return (
    <div className="flex flex-col gap-4">
      <p
        className="bg-muted rounded-lg p-3 text-center font-mono text-sm break-words select-all"
        data-testid="recovery-code"
      >
        {code}
      </p>
      <div className="flex gap-2">
        <Button type="button" variant="outline" className="flex-1" onClick={() => void copy()}>
          <CopyIcon />
          Copiar
        </Button>
        <Button
          type="button"
          variant="outline"
          className="flex-1"
          onClick={() => download(username, code)}
        >
          <DownloadIcon />
          Descargar
        </Button>
      </div>
      <p className="text-muted-foreground text-sm">
        No se vuelve a mostrar y sirve una sola vez. Si pierdes la contraseña y el código, nadie
        puede devolverte la cuenta.
      </p>
      <div className="flex items-center gap-2">
        <Checkbox
          id="code-saved"
          checked={saved}
          onCheckedChange={(value) => setSaved(value === true)}
        />
        <Label htmlFor="code-saved">Lo he guardado en un lugar seguro</Label>
      </div>
      <Button type="button" disabled={!saved} onClick={onDone}>
        Continuar
      </Button>
    </div>
  );
}

/** The code after signing up or recovering the account, before the app. */
export function RecoveryCodeScreen(props: RecoveryCodeProps) {
  return (
    <AuthCard
      title="Guarda tu código de recuperación"
      description="Es la única forma de entrar si olvidas la contraseña."
    >
      <RecoveryCode {...props} />
    </AuthCard>
  );
}
