import type { RagSource } from '@/lib/api';
import { citedNumbers } from './markdown/remark-citations';
import { safeUrl } from './markdown/safe-url';
import { CORRECTIONS, sourceName } from './sources';

export interface SourcesListProps {
  sources: RagSource[];
  /** The reply, to tell the sources it cites from the ones it was only given. */
  content: string;
  /** Open a correction (its rated message id) in the "Correcciones" page. */
  onOpenCorrection?: (messageId: number) => void;
}

/**
 * "Fuentes (N)" under a reply, folded by default (docs/specs/rag.md): every fragment sent to the
 * model, cited or not.
 */
export function SourcesList({ sources, content, onOpenCorrection }: SourcesListProps) {
  if (sources.length === 0) return null;
  const cited = citedNumbers(content);
  return (
    <details className="text-muted-foreground px-2 text-xs">
      <summary className="hover:text-foreground w-fit cursor-pointer select-none">
        Fuentes ({sources.length})
      </summary>
      <ol className="mt-1 flex flex-col gap-1">
        {sources.map((s) => (
          <li key={s.n} className="flex min-w-0 gap-1.5">
            <span className="shrink-0 tabular-nums">[{s.n}]</span>
            <Source source={s} onOpenCorrection={onOpenCorrection} />
            <span className="shrink-0">
              · {cited.has(s.n) ? 'citada' : 'consultada, sin citar'}
            </span>
          </li>
        ))}
      </ol>
    </details>
  );
}

function Source({
  source,
  onOpenCorrection,
}: {
  source: RagSource;
  onOpenCorrection?: (messageId: number) => void;
}) {
  const messageId = Number(source.path);
  if (source.source === CORRECTIONS) {
    return onOpenCorrection && Number.isInteger(messageId) ? (
      <button
        type="button"
        className="text-primary underline underline-offset-2"
        onClick={() => onOpenCorrection(messageId)}
      >
        Tu corrección
      </button>
    ) : (
      <span>Tu corrección</span>
    );
  }
  const url = safeUrl(source.url);
  const text = (
    <>
      <span className="font-medium">{sourceName(source)}</span>
      {source.heading && <span className="truncate"> · {source.heading}</span>}
    </>
  );
  return url ? (
    <a
      href={url}
      title={url}
      target="_blank"
      rel="noopener noreferrer"
      className="text-primary min-w-0 truncate underline underline-offset-2"
    >
      {text}
    </a>
  ) : (
    <span className="min-w-0 truncate">{text}</span>
  );
}
