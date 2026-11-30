import { BrainIcon } from 'lucide-react';
import { Button } from '@/components/ui/button';

/** "Recordar" under one of the user's messages: opens the memory form with its text. */
export function RememberButton({ onRemember }: { onRemember: () => void }) {
  return (
    <Button
      type="button"
      variant="ghost"
      size="xs"
      aria-label="Recordar este mensaje"
      title="Guardar en la memoria"
      className="text-muted-foreground opacity-0 transition-opacity group-hover:opacity-100 focus-visible:opacity-100 [@media(hover:none)]:opacity-100"
      onClick={onRemember}
    >
      <BrainIcon />
      Recordar
    </Button>
  );
}
