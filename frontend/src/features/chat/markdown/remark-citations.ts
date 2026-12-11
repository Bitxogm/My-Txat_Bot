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

const MARKER = /\[(\d{1,2})\]/g;

/**
 * Turns the [n] markers of a reply into citations (docs/specs/rag.md), only for the numbers of
 * fragments that were really sent; any other [n] (made up by the model) stays plain text. Only
 * text nodes: code and inline code keep their brackets.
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

function split(text: string, labels: Map<number, string>): MdastNode[] {
  const parts: MdastNode[] = [];
  let last = 0;
  for (const match of text.matchAll(MARKER)) {
    const n = Number(match[1]);
    const label = labels.get(n);
    if (label === undefined) continue;
    const start = match.index ?? 0;
    if (start > last) parts.push({ type: 'text', value: text.slice(last, start) });
    parts.push({
      type: 'citation',
      data: {
        hName: 'sup',
        hProperties: { className: ['citation'], title: label, 'data-citation': String(n) },
        hChildren: [{ type: 'text', value: `[${n}]` }],
      },
    });
    last = start + match[0].length;
  }
  if (parts.length === 0) return [{ type: 'text', value: text }];
  if (last < text.length) parts.push({ type: 'text', value: text.slice(last) });
  return parts;
}
