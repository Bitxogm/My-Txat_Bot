interface MdastNode {
  type: string;
  value?: string;
  children?: MdastNode[];
  data?: Record<string, unknown>;
}

/** What a citation shows on hover: number, source and section. */
export interface CitationLabel {
  n: number;
  label: string;
}

// Bounded and linear (docs/specs/rag-hybrid.md, Citas): fixed repetition counts, no nested
// quantifiers. Matches [n], [n, m] (up to 10 numbers), [fragmento n] and [fragmento n=n].
const MARKER = /\[(?:fragmento\s{0,3}(?:n\s?=\s?)?)?\d{1,2}(?:\s{0,2},\s{0,2}\d{1,2}){0,9}\]/gi;
const NUMBER = /\d{1,2}/g;

// Bounded like MARKER: an unclosed fence runs to the end, as in Markdown.
const CODE = /```[\s\S]*?(?:```|$)|~~~[\s\S]*?(?:~~~|$)|`[^`\n]*`/g;

/** Numbers a reply cites with the markers `remarkCitations` accepts, leaving code out. */
export function citedNumbers(content: string): Set<number> {
  const cited = new Set<number>();
  for (const marker of content.replace(CODE, ' ').matchAll(MARKER)) {
    for (const n of marker[0].matchAll(NUMBER)) cited.add(Number(n[0]));
  }
  return cited;
}

/**
 * Turns the citation markers of a reply into citations (docs/specs/rag.md,
 * docs/specs/rag-hybrid.md). Besides `[n]` it accepts `[n, m]`, `[fragmento n]` and
 * `[fragmento n=n]`, case-insensitive.
 *
 * Only the numbers of fragments that were really sent become citations, each rendered as its own
 * `<sup class="citation">` with the canonical `[n]` text and the label as a hast `title`
 * property (escaped by React). In a group, repeated numbers are shown once, and numbers that were
 * not sent stay as plain text `[n]` next to the valid ones: `[1, 7]` with only 1 sent renders
 * `[1]` as a citation followed by the text `[7]`. A marker without any sent number is left
 * untouched. Only text nodes: code and inline code keep their brackets.
 */
export function remarkCitations(citations: CitationLabel[]) {
  const labels = new Map(citations.map((c) => [c.n, c.label]));
  return () => (tree: MdastNode) => {
    if (labels.size === 0) return;
    const walk = (node: MdastNode) => {
      if (!node.children) return;
      node.children = node.children.flatMap((child) => {
        if (child.type !== 'text' || !child.value) {
          walk(child);
          return [child];
        }
        return split(child.value, labels);
      });
    };
    walk(tree);
  };
}

function citation(n: number, label: string): MdastNode {
  return {
    type: 'citation',
    data: {
      hName: 'sup',
      hProperties: { className: ['citation'], title: label, 'data-citation': String(n) },
      hChildren: [{ type: 'text', value: `[${n}]` }],
    },
  };
}

function split(text: string, labels: Map<number, string>): MdastNode[] {
  const parts: MdastNode[] = [];
  let last = 0;
  const pushText = (value: string) => {
    if (!value) return;
    const prev = parts.at(-1);
    if (prev?.type === 'text') prev.value += value;
    else parts.push({ type: 'text', value });
  };
  for (const match of text.matchAll(MARKER)) {
    const numbers = [...new Set(Array.from(match[0].matchAll(NUMBER), (m) => Number(m[0])))];
    if (!numbers.some((n) => labels.has(n))) continue;
    const start = match.index ?? 0;
    pushText(text.slice(last, start));
    for (const n of numbers) {
      const label = labels.get(n);
      if (label === undefined) pushText(`[${n}]`);
      else parts.push(citation(n, label));
    }
    last = start + match[0].length;
  }
  if (parts.length === 0) return [{ type: 'text', value: text }];
  pushText(text.slice(last));
  return parts;
}
