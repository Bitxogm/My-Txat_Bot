import { Checkbox } from '@/components/ui/checkbox';
import { Label } from '@/components/ui/label';

interface RememberMeProps {
  checked: boolean;
  onChange: (checked: boolean) => void;
}

/** Keeps the session after closing the browser. */
export function RememberMe({ checked, onChange }: RememberMeProps) {
  return (
    <div className="flex items-center gap-2">
      <Checkbox
        id="remember"
        checked={checked}
        onCheckedChange={(value) => onChange(value === true)}
      />
      <Label htmlFor="remember">Recordarme</Label>
    </div>
  );
}
