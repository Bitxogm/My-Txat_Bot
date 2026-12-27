import { lazy, Suspense, useEffect, useRef } from 'react';
import { ErrorBoundary } from '@/components/error-boundary';
import { attachmentContentUrl, type MessageFeedback } from '@/lib/api';
import { cn } from '@/lib/utils';
import { FeedbackButtons } from '@/features/feedback/feedback-buttons';
import { citationLabels } from './sources';
import { SourcesList } from './sources-list';
import { RememberButton } from '@/features/memory/remember-button';
import { AttachmentChip } from './attachment-chip';
import { HistoryNotice } from './history-notice';
import { PendingReply } from './pending-reply';
import { canRate, type UiMessage } from './use-chat';

const STATUS_NOTE: Partial<Record<UiMessage['status'], string>> = {
  stopped: 'Respuesta detenida.',
  error: 'No se pudo completar la respuesta.',
};

// Loaded on demand: react-markdown + GFM + highlighting are ~75 kB gzipped, not needed to log in.
const Markdown = lazy(() =>
  import('./markdown/markdown').then((module) => ({ default: module.Markdown })),
);

function PlainText({ text }: { text: string }) {
  return <div className="whitespace-pre-wrap">{text}</div>;
}

const EMPTY_REPLY_NOTE = 'El modelo no devolvió ninguna respuesta.';

function noteFor(message: UiMessage): { text: string; isError: boolean } | null {
  const empty = message.role === 'assistant' && message.content.trim() === '';
  // Replies saved as "done" with no text (e.g. a reasoning model that ran out of length).
  if (empty && message.status === 'done') return { text: EMPTY_REPLY_NOTE, isError: true };
  const text = STATUS_NOTE[message.status];
  return text ? { text, isError: message.status === 'error' } : null;
}

export function MessageList({
  messages,
  loading = false,
  conversationId = null,
  localModel = false,
  onRate,
  highlightId = null,
  onRemember,
  onOpenCorrection,
}: {
  messages: UiMessage[];
  loading?: boolean;
  /** Needed to show image thumbnails. */
  conversationId?: string | null;
  /** The reply comes from a local model, which may have to load before the first token. */
  localModel?: boolean;
  /** Rate a reply (null removes it). Without it, no rating buttons. */
  onRate?: (messageId: string, feedback: MessageFeedback | null) => Promise<boolean>;
  /** Server id of a message to scroll to and mark (e.g. opened from the corrections page). */
  highlightId?: number | null;
  /** "Recordar" on the user's messages: opens the memory form with that text (ADR-025). */
  onRemember?: (text: string) => void;
  /** "Tu corrección" in a reply's sources: open that rating in "Correcciones". */
  onOpenCorrection?: (messageId: number) => void;
}) {
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const container = containerRef.current;
    if (container) container.scrollTop = container.scrollHeight;
  }, [messages]);

  // After the scroll to the bottom above, so it wins when both run.
  useEffect(() => {
    if (highlightId === null) return;
    document.getElementById(`message-${highlightId}`)?.scrollIntoView?.({ block: 'center' });
  }, [highlightId, messages]);

  return (
    <div
      ref={containerRef}
      role="log"
      aria-live="polite"
      aria-label="Conversación"
      className="flex-1 overflow-y-auto"
    >
      <div className="mx-auto flex w-full max-w-3xl flex-col gap-4 px-4 py-6">
        {loading ? (
          <p className="text-muted-foreground mt-24 text-center text-sm">Cargando conversación…</p>
        ) : messages.length === 0 ? (
          <p className="text-muted-foreground mt-24 text-center text-sm">
            Escribe un mensaje para empezar.
          </p>
        ) : (
          messages.map((message) => {
            const note = noteFor(message);
            const showBubble = message.content !== '' || message.status === 'streaming';
            return (
              <article
                key={message.id}
                id={message.serverId !== undefined ? `message-${message.serverId}` : undefined}
                aria-label={message.role === 'user' ? 'Tú' : 'Asistente'}
                aria-current={
                  highlightId !== null && message.serverId === highlightId ? 'true' : undefined
                }
                className={cn(
                  'group flex flex-col gap-1',
                  message.role === 'user' ? 'items-end' : 'items-start',
                  highlightId !== null &&
                    message.serverId === highlightId &&
                    'ring-primary/60 ring-offset-background rounded-2xl ring-2 ring-offset-4',
                )}
              >
                {conversationId && message.attachments.some((a) => a.kind === 'image') && (
                  <ul aria-label="Imágenes enviadas" className="flex flex-wrap justify-end gap-2">
                    {message.attachments
                      .filter((a) => a.kind === 'image')
                      .map((image) => {
                        const url = attachmentContentUrl(conversationId, image.id);
                        return (
                          <li key={image.id}>
                            <a
                              href={url}
                              target="_blank"
                              rel="noopener noreferrer"
                              title={`${image.filename} (abrir en otra pestaña)`}
                            >
                              <img
                                src={url}
                                alt={image.filename}
                                loading="lazy"
                                className="bg-muted max-h-40 max-w-60 rounded-lg border object-contain"
                              />
                            </a>
                          </li>
                        );
                      })}
                  </ul>
                )}
                {message.attachments.some((a) => a.kind !== 'image' || !conversationId) && (
                  <ul aria-label="Ficheros enviados" className="flex flex-wrap justify-end gap-1.5">
                    {message.attachments
                      .filter((a) => a.kind !== 'image' || !conversationId)
                      .map((file) => (
                        <li key={file.id}>
                          <AttachmentChip
                            filename={file.filename}
                            sizeBytes={file.size_bytes}
                            truncated={file.truncated}
                          />
                        </li>
                      ))}
                  </ul>
                )}
                {showBubble && (
                  <div
                    className={cn(
                      'rounded-2xl px-4 py-2 text-sm leading-relaxed break-words',
                      message.role === 'user'
                        ? 'bg-primary text-primary-foreground max-w-[85%] whitespace-pre-wrap'
                        : 'bg-muted text-foreground w-full max-w-full min-w-0',
                    )}
                  >
                    {!message.content ? (
                      <PendingReply localModel={localModel} />
                    ) : message.role === 'assistant' ? (
                      // Model output is rendered as Markdown; user text stays literal.
                      // If the renderer throws (pathological nesting, chunk failed to load), this
                      // message falls back to plain text instead of blanking the whole app.
                      <ErrorBoundary fallback={<PlainText text={message.content} />}>
                        <Suspense fallback={<PlainText text={message.content} />}>
                          <Markdown
                            content={message.content}
                            citations={citationLabels(message.sources)}
                          />
                        </Suspense>
                      </ErrorBoundary>
                    ) : (
                      message.content
                    )}
                  </div>
                )}
                {note && (
                  <span
                    className={cn(
                      'px-2 text-xs',
                      note.isError ? 'text-destructive' : 'text-muted-foreground',
                    )}
                  >
                    {note.text}
                  </span>
                )}
                {message.role === 'assistant' && message.context && (
                  <HistoryNotice
                    use={message.context}
                    conversationId={conversationId}
                    repliedAt={message.createdAt}
                  />
                )}
                {message.role === 'assistant' && message.sources && (
                  <SourcesList
                    sources={message.sources}
                    content={message.content}
                    onOpenCorrection={onOpenCorrection}
                  />
                )}
                {onRemember && message.role === 'user' && message.content.trim() && (
                  <RememberButton onRemember={() => onRemember(message.content)} />
                )}
                {onRate && canRate(message) && (
                  <FeedbackButtons
                    feedback={message.feedback ?? null}
                    onRate={(feedback) => onRate(message.id, feedback)}
                  />
                )}
              </article>
            );
          })
        )}
      </div>
    </div>
  );
}
