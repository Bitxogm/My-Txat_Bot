import type { MemoryCategory } from '@/lib/api';

/** Labels and hints of the memory categories (the API uses the codes, ADR-025). */
export const MEMORY_CATEGORIES: { value: MemoryCategory; label: string; hint: string }[] = [
  {
    value: 'environment',
    label: 'Entorno',
    hint: 'Sistema y herramientas que usas: «Kali en VM con zsh», «no tengo Burp Pro».',
  },
  {
    value: 'level',
    label: 'Nivel',
    hint: 'Qué dominas y qué estás aprendiendo: «web sólido, empezando con AD».',
  },
  {
    value: 'preferences',
    label: 'Preferencias',
    hint: 'Cómo quieres las respuestas: «comandos completos listos para copiar».',
  },
  {
    value: 'in_progress',
    label: 'En curso',
    hint: 'El reto o la máquina de ahora. Se archiva sola tras 14 días sin editarse.',
  },
];

/** Spanish label of a category code. */
export function categoryLabel(category: MemoryCategory): string {
  return MEMORY_CATEGORIES.find((c) => c.value === category)?.label ?? category;
}
