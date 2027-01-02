import { useRef, useState } from 'react';
import { CloudIcon, RotateCwIcon, TriangleAlertIcon } from 'lucide-react';
import { Button } from '@/components/ui/button';
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import type { ModelInfo, UnavailableProvider } from '@/lib/api';
import { modelLabel } from './model-label';
import type { ModelsStatus } from './use-models';

interface ModelSelectProps {
  models: ModelInfo[];
  /** Providers that failed to list their models, with the reason. */
  unavailable: UnavailableProvider[];
  value: string;
  onChange: (name: string) => void;
  status: ModelsStatus;
  onReload: () => void;
  disabled?: boolean;
}

const GROUPS = [
  { label: 'Local', remote: false },
  { label: 'Nube (sale de tu red)', remote: true },
] as const;

// Value of the options that retry a provider. No model id starts with a line break.
const RETRY = '\nretry/';

function details(model: ModelInfo): string {
  return [
    model.label && model.provider,
    model.parameter_size,
    model.quantization,
    model.vision && 've imágenes',
  ]
    .filter(Boolean)
    .join(' · ');
}

export function ModelSelect({
  models,
  unavailable,
  value,
  onChange,
  status,
  onReload,
  disabled,
}: ModelSelectProps) {
  const [open, setOpen] = useState(false);
  const retried = useRef(false);
  const selected = models.find((m) => m.name === value);
  const placeholder =
    status === 'loading'
      ? 'Cargando modelos…'
      : status === 'error'
        ? 'Modelos no disponibles'
        : models.length > 0
          ? 'Elige un modelo'
          : 'No hay modelos';

  // The ones that failed go before the cloud models: after a long list nobody would see them.
  const group = ({ label, remote }: (typeof GROUPS)[number]) => {
    const inGroup = models.filter((m) => m.remote === remote);
    return inGroup.length === 0 ? null : (
      <SelectGroup key={label}>
        <SelectLabel>{`${label} · ${inGroup.length}`}</SelectLabel>
        {inGroup.map((model) => (
          <SelectItem key={model.name} value={model.name} title={model.name}>
            <span className="flex min-w-0 flex-col">
              <span className="break-words">{modelLabel(model, models)}</span>
              {details(model) && (
                <span className="text-muted-foreground text-xs">{details(model)}</span>
              )}
            </span>
          </SelectItem>
        ))}
      </SelectGroup>
    );
  };

  return (
    <div className="flex min-w-0 items-center gap-2">
      <Select
        value={selected ? value : ''}
        onValueChange={(next) => {
          if (next.startsWith(RETRY)) {
            retried.current = true;
            if (status !== 'loading') onReload();
          } else if (next) {
            onChange(next);
          }
        }}
        open={open}
        onOpenChange={(next) => {
          // Retrying keeps the list open, to see how it went.
          if (!next && retried.current) retried.current = false;
          else setOpen(next);
        }}
        disabled={disabled || (models.length === 0 && unavailable.length === 0)}
      >
        <SelectTrigger
          size="sm"
          className="data-placeholder:text-foreground max-w-64 min-w-0 disabled:opacity-80"
          aria-label="Modelo"
          title={selected?.name}
        >
          <SelectValue placeholder={placeholder}>
            {selected && (
              <span className="flex min-w-0 items-center gap-1.5">
                {/* From `remote`, never from the name: the provider writes that one. */}
                {selected.remote && (
                  <>
                    <CloudIcon aria-hidden="true" />
                    <span className="max-sm:sr-only">Nube:</span>
                  </>
                )}
                <span className="truncate">{modelLabel(selected, models)}</span>
              </span>
            )}
          </SelectValue>
        </SelectTrigger>
        <SelectContent
          position="popper"
          align="end"
          className="max-w-[min(28rem,calc(100vw-1rem))]"
        >
          {group(GROUPS[0])}
          {unavailable.map((provider) => (
            <SelectGroup key={provider.name}>
              <SelectLabel>{provider.name}</SelectLabel>
              <SelectItem value={RETRY + provider.name}>
                <span className="flex min-w-0 items-start gap-2">
                  <TriangleAlertIcon className="mt-0.5" aria-hidden="true" />
                  <span className="flex min-w-0 flex-col gap-1">
                    <span className="break-words first-letter:uppercase">{provider.message}</span>
                    <span className="font-medium underline">
                      {status === 'loading' ? 'Reintentando…' : 'Reintentar'}
                    </span>
                  </span>
                </span>
              </SelectItem>
            </SelectGroup>
          ))}
          {group(GROUPS[1])}
        </SelectContent>
      </Select>
      <Button
        variant="ghost"
        size="icon-sm"
        onClick={onReload}
        disabled={status === 'loading'}
        aria-label="Recargar modelos"
        title="Recargar modelos"
      >
        <RotateCwIcon />
      </Button>
    </div>
  );
}
