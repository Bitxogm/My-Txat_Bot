import type { ModelInfo } from '@/lib/api';

/**
 * How a model is shown: the provider's readable name, or its id. If another one has the same
 * name or id, the id goes after it, so they can be told apart.
 */
export function modelLabel(model: ModelInfo, models: ModelInfo[]): string {
  if (!model.label) return model.name;
  const shown = model.label.toLowerCase();
  const repeated = models.some(
    (m) =>
      m.name !== model.name && [m.label, m.name].some((other) => other?.toLowerCase() === shown),
  );
  return repeated ? `${model.label} (${model.name})` : model.label;
}
