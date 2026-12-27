import { useEffect, useState } from 'react';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import {
  discardHistorySummary,
  getHistorySummary,
  type HistorySummary,
  type HistoryUse,
} from '@/lib/api';
import { notifyError } from '@/lib/notify-error';
import { compareSummary, historyText } from './history-use';

export interface HistoryNoticeProps {
  use: HistoryUse;
  conversationId: string | null;
  /** When the reply was saved, to tell whether the summary is still the one it was sent. */
  repliedAt?: string;
}

/**
 * Under a reply that wasn't sent the whole conversation: how many of the oldest messages went
 * summarised, or didn't go (docs/specs/history-summary.md). The summary opens in a dialog.
 */
export function HistoryNotice({ use, conversationId, repliedAt }: HistoryNoticeProps) {
  const [open, setOpen] = useState(false);
  const text = historyText(use);
  if (!text) return null;
  if (use.summarized === 0 || conversationId === null) {
    return <span className="text-muted-foreground px-2 text-xs">{text}</span>;
  }
  return (
    <>
      <button
        type="button"
        className="text-muted-foreground hover:text-foreground w-fit cursor-pointer px-2 text-left text-xs underline underline-offset-2"
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
      >
        {text}
      </button>
      <Dialog open={open} onOpenChange={setOpen}>
        {open && (
          <SummaryDialog
            conversationId={conversationId}
            summarized={use.summarized}
            repliedAt={repliedAt}
            onClose={() => setOpen(false)}
          />
        )}
      </Dialog>
    </>
  );
}

const STATE_NOTE = {
  same: null,
  changed: 'Ha cambiado desde esta respuesta: esto es lo que hay ahora.',
  gone: 'El resumen que usó esta respuesta ya no existe.',
} as const;

function SummaryDialog({
  conversationId,
  summarized,
  repliedAt,
  onClose,
}: {
  conversationId: string;
  summarized: number;
  repliedAt?: string;
  onClose: () => void;
}) {
  const [summary, setSummary] = useState<HistorySummary | null>(null);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    getHistorySummary(conversationId, controller.signal).then(setSummary, (error: unknown) => {
      if (controller.signal.aborted) return;
      setFailed(true);
      notifyError(error);
    });
    return () => controller.abort();
  }, [conversationId]);

  async function discard() {
    setBusy(true);
    try {
      await discardHistorySummary(conversationId);
      toast.success('Resumen descartado. Los mensajes siguen en la conversación.');
      onClose();
    } catch (error) {
      notifyError(error);
      setBusy(false);
    }
  }

  const note = summary && STATE_NOTE[compareSummary(summary.parts, summarized, repliedAt)];
  return (
    <DialogContent className="sm:max-w-2xl">
      <DialogHeader>
        <DialogTitle>Resumen de los mensajes antiguos</DialogTitle>
        <DialogDescription>
          Lo escribe el modelo y puede equivocarse. Los mensajes originales no se tocan.
        </DialogDescription>
      </DialogHeader>
      <div className="flex max-h-[60vh] flex-col gap-3 overflow-y-auto text-sm" aria-live="polite">
        {!summary && <p>{failed ? 'No se pudo cargar el resumen.' : 'Cargando resumen…'}</p>}
        {note && <p>{note}</p>}
        {summary && !summary.enabled && (
          <p>Los resúmenes están desactivados: el modelo ya no lo recibe.</p>
        )}
        {summary?.parts.map((part) => (
          <section key={part.first_message_id} className="flex flex-col gap-1">
            <h3 className="text-muted-foreground text-xs">
              {part.messages === 1 ? '1 mensaje' : `${part.messages} mensajes`} · {part.model}
            </h3>
            {/* Plain text on purpose: it may quote anything pasted in the conversation. */}
            <p className="break-words whitespace-pre-wrap">
              {part.text || 'Sin datos que conservar.'}
            </p>
          </section>
        ))}
      </div>
      <DialogFooter>
        {summary && summary.parts.length > 0 && (
          <Button variant="outline" disabled={busy} onClick={() => void discard()}>
            Descartar resumen
          </Button>
        )}
        <Button onClick={onClose}>Cerrar</Button>
      </DialogFooter>
    </DialogContent>
  );
}
