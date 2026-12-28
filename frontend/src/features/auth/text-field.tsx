import { useId, useState, type ComponentProps } from 'react';
import { EyeIcon, EyeOffIcon } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';

interface TextFieldProps extends Omit<ComponentProps<typeof Input>, 'onChange' | 'id'> {
  label: string;
  value: string;
  onChange: (value: string) => void;
  help?: string;
  error?: string;
}

/** An input with its label, help and error. With `type="password"`, a button to show it. */
export function TextField({ label, onChange, help, error, type, ...input }: TextFieldProps) {
  const id = useId();
  const [shown, setShown] = useState(false);
  const secret = type === 'password';
  const describedBy = [help && `${id}-help`, error && `${id}-error`].filter(Boolean).join(' ');
  const action = shown ? 'Ocultar' : 'Mostrar';

  return (
    <div className="flex flex-col gap-2">
      <Label htmlFor={id}>{label}</Label>
      <div className="relative">
        <Input
          {...input}
          id={id}
          type={secret && !shown ? 'password' : 'text'}
          onChange={(event) => onChange(event.target.value)}
          autoCapitalize="none"
          autoCorrect="off"
          spellCheck={false}
          className={secret ? 'pr-10' : undefined}
          aria-invalid={error !== undefined}
          aria-describedby={describedBy || undefined}
        />
        {secret && (
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            className="text-muted-foreground absolute inset-y-0 right-0.5 my-auto"
            onClick={() => setShown(!shown)}
            aria-label={`${action}: ${label.toLowerCase()}`}
            title={action}
          >
            {shown ? <EyeOffIcon /> : <EyeIcon />}
          </Button>
        )}
      </div>
      {help && (
        <p id={`${id}-help`} className="text-muted-foreground text-xs">
          {help}
        </p>
      )}
      {error && (
        <p id={`${id}-error`} role="alert" className="text-destructive text-sm">
          {error}
        </p>
      )}
    </div>
  );
}
