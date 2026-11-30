import { useId, useState, type FormEvent } from 'react';
import { InfoIcon, ShieldAlertIcon, TriangleAlertIcon } from 'lucide-react';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Label } from '@/components/ui/label';
import { NativeSelect, NativeSelectOption } from '@/components/ui/native-select';
import { Switch } from '@/components/ui/switch';
import { Textarea } from '@/components/ui/textarea';
import type { MemoryCategory, MemoryInput } from '@/lib/api';
import { cn } from '@/lib/utils';
import { MEMORY_CATEGORIES } from './categories';
import { sensitiveWarnings, type SensitiveKind } from './sensitive';
import { MEMORY_MAX_CHARS, toMemoryText } from './text';
import type { MemorySaveResult } from './use-memories';

/** Props of the memory form (also reused by "Recordar" in the chat). */
export interface MemoryFormProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Values to start from: an entry being edited, or a message to remember. */
  initial?: Partial<MemoryInput>;
  /** Editing an existing entry (changes the title and the save label). */
  editing?: boolean;
  onSave: (input: MemoryInput) => Promise<MemorySaveResult>;
}

const WARNING_STYLE: Record<SensitiveKind, { icon: typeof InfoIcon; className: string }> = {
  network: { icon: InfoIcon, className: 'text-muted-foreground' },
  opaque: { icon: TriangleAlertIcon, className: 'text-foreground rounded-md border p-2' },
  secret: {
    icon: ShieldAlertIcon,
    className: 'text-destructive border-destructive rounded-md border-2 p-2 font-medium',
  },
};

/** Create or edit a memory entry. Warnings about IPs, domains and secrets never block saving. */
export function MemoryForm({ open, onOpenChange, ...rest }: MemoryFormProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      {open && <MemoryFormContent onOpenChange={onOpenChange} {...rest} />}
    </Dialog>
  );
}

function MemoryFormContent({
  onOpenChange,
  initial,
  editing = false,
  onSave,
}: Omit<MemoryFormProps, 'open'>) {
  const id = useId();
  const [category, setCategory] = useState<MemoryCategory>(initial?.category ?? 'environment');
  const [text, setText] = useState(toMemoryText(initial?.text ?? ''));
  const [isActive, setIsActive] = useState(initial?.is_active ?? true);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const warnings = sensitiveWarnings(text);
  const hint = MEMORY_CATEGORIES.find((c) => c.value === category)?.hint;

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    const result = await onSave({ category, text: text.trim(), is_active: isActive });
    setBusy(false);
    if (result.ok) onOpenChange(false);
    else if (result.message) setError(result.message);
  }

  return (
    <DialogContent className="sm:max-w-lg">
      <DialogHeader>
        <DialogTitle>{editing ? 'Editar memoria' : 'Nueva memoria'}</DialogTitle>
        <DialogDescription>
          Una línea sobre ti que el modelo tendrá en cuenta en cada conversación. Son datos, no
          órdenes: no cambian sus reglas.
        </DialogDescription>
      </DialogHeader>
      <form id={`${id}-form`} onSubmit={handleSubmit} className="flex flex-col gap-4">
        <div className="grid gap-1.5">
          <Label htmlFor={`${id}-category`}>Categoría</Label>
          <NativeSelect
            id={`${id}-category`}
            value={category}
            onChange={(e) => setCategory(e.target.value as MemoryCategory)}
          >
            {MEMORY_CATEGORIES.map((c) => (
              <NativeSelectOption key={c.value} value={c.value}>
                {c.label}
              </NativeSelectOption>
            ))}
          </NativeSelect>
          <p className="text-muted-foreground text-xs">{hint}</p>
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor={`${id}-text`}>Texto</Label>
          <Textarea
            id={`${id}-text`}
            value={text}
            maxLength={MEMORY_MAX_CHARS}
            rows={3}
            required
            aria-describedby={`${id}-count ${id}-warnings`}
            onChange={(e) => setText(toMemoryText(e.target.value))}
          />
          <p id={`${id}-count`} className="text-muted-foreground text-right text-xs">
            {text.length} / {MEMORY_MAX_CHARS}
          </p>
          <div id={`${id}-warnings`} role="status" className="flex flex-col gap-2 text-xs">
            {warnings.map((w) => {
              const { icon: Icon, className } = WARNING_STYLE[w.kind];
              return (
                <p
                  key={w.kind}
                  data-kind={w.kind}
                  className={cn('flex items-start gap-1.5', className)}
                >
                  <Icon className="mt-px size-3.5 shrink-0" aria-hidden="true" />
                  {w.message}
                </p>
              );
            })}
          </div>
        </div>
        <div className="flex items-center gap-2">
          <Switch id={`${id}-active`} checked={isActive} onCheckedChange={setIsActive} />
          <Label htmlFor={`${id}-active`} className="font-normal">
            Activa (se envía al modelo)
          </Label>
        </div>
        {error && (
          <p role="alert" className="text-destructive text-sm">
            {error}
          </p>
        )}
      </form>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
          Cancelar
        </Button>
        <Button type="submit" form={`${id}-form`} disabled={busy || !text.trim()}>
          {editing ? 'Guardar' : 'Añadir'}
        </Button>
      </DialogFooter>
    </DialogContent>
  );
}
