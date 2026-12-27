import type { HistorySummaryPart, HistoryUse } from '@/lib/api';

/** The notice of a reply that wasn't sent every message, or null if it was. */
export function historyText({ summarized, dropped }: HistoryUse): string | null {
  if (summarized > 0) {
    const used =
      summarized === 1
        ? 'Resumen en uso: el mensaje más antiguo va resumido'
        : `Resumen en uso: los ${summarized} mensajes más antiguos van resumidos`;
    if (dropped === 0) return used;
    return `${used} y ${dropped === 1 ? 'otro no se ha enviado' : `otros ${dropped} no se han enviado`}`;
  }
  if (dropped === 0) return null;
  return dropped === 1
    ? 'El mensaje más antiguo no se ha enviado'
    : `Los ${dropped} mensajes más antiguos no se han enviado`;
}

/**
 * Whether the summary of now is the one a reply was sent. That reply got the first parts, up to
 * `summarized` messages: they must still end there and be older than the reply.
 */
export function compareSummary(
  parts: HistorySummaryPart[],
  summarized: number,
  repliedAt?: string,
): 'same' | 'changed' | 'gone' {
  if (parts.length === 0) return 'gone';
  let covered = 0;
  for (const part of parts) {
    if (covered >= summarized) break;
    if (repliedAt && Date.parse(part.created_at) > Date.parse(repliedAt)) return 'changed';
    covered += part.messages;
  }
  return covered === summarized ? 'same' : 'changed';
}
