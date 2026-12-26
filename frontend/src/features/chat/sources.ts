import type { RagSource } from '@/lib/api';
import type { CitationLabel } from './markdown/remark-citations';

export const CORRECTIONS = 'corrections';

/** The name a source shows: "Tu corrección" for the user's own, else its configured label. */
export function sourceName(source: RagSource): string {
  return source.source === CORRECTIONS ? 'Tu corrección' : source.label || source.source;
}

const NONE: CitationLabel[] = [];
// Same array for the same sources, so the memoized Markdown of a finished reply never re-parses.
const labelsCache = new WeakMap<RagSource[], CitationLabel[]>();

/** Hover text of each [n] citation of a reply. */
export function citationLabels(sources: RagSource[] | undefined): CitationLabel[] {
  if (!sources || sources.length === 0) return NONE;
  let labels = labelsCache.get(sources);
  if (!labels) {
    labels = buildLabels(sources);
    labelsCache.set(sources, labels);
  }
  return labels;
}

function buildLabels(sources: RagSource[]): CitationLabel[] {
  return sources.map((s) => ({
    n: s.n,
    label: [`[${s.n}] ${sourceName(s)}`, s.source === CORRECTIONS ? '' : s.heading]
      .filter(Boolean)
      .join(' · '),
  }));
}
