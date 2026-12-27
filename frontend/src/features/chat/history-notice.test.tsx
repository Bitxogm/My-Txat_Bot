import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  discardHistorySummary,
  getHistorySummary,
  type HistorySummary,
  type HistorySummaryPart,
} from '@/lib/api';
import { notifyError } from '@/lib/notify-error';
import { HistoryNotice } from './history-notice';
import { compareSummary, historyText } from './history-use';

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  getHistorySummary: vi.fn(),
  discardHistorySummary: vi.fn(),
}));
vi.mock('@/lib/notify-error', () => ({ notifyError: vi.fn() }));

const REPLIED = '2026-12-27T10:00:00+00:00';

function part(first: number, messages: number, extra: Partial<HistorySummaryPart> = {}) {
  return {
    first_message_id: first,
    last_message_id: first + messages - 1,
    messages,
    text: '- IP: 10.10.11.42\nSe probó FTP.',
    model: 'qwen3.5:9b',
    created_at: '2026-12-27T09:00:00.123456Z',
    ...extra,
  };
}

function serve(parts: HistorySummaryPart[], extra: Partial<HistorySummary> = {}) {
  vi.mocked(getHistorySummary).mockResolvedValue({ enabled: true, parts, ...extra });
}

async function openNotice(summarized = 4) {
  const user = userEvent.setup();
  render(
    <HistoryNotice use={{ summarized, dropped: 0 }} conversationId="c1" repliedAt={REPLIED} />,
  );
  await user.click(screen.getByRole('button', { name: /Resumen en uso/ }));
  return user;
}

beforeEach(() => vi.clearAllMocks());

describe('historyText', () => {
  it.each([
    [14, 0, 'Resumen en uso: los 14 mensajes más antiguos van resumidos'],
    [4, 2, 'Resumen en uso: los 4 mensajes más antiguos van resumidos y otros 2 no se han enviado'],
    [4, 1, 'Resumen en uso: los 4 mensajes más antiguos van resumidos y otro no se ha enviado'],
    [0, 14, 'Los 14 mensajes más antiguos no se han enviado'],
    [0, 1, 'El mensaje más antiguo no se ha enviado'],
    [0, 0, null],
  ])('%i summarised and %i left out', (summarized, dropped, text) => {
    expect(historyText({ summarized, dropped })).toBe(text);
  });
});

describe('compareSummary', () => {
  it('knows whether the summary is still the one of that reply', () => {
    const later = { created_at: '2026-12-27T10:00:01Z' };

    expect(compareSummary([part(1, 4)], 4, REPLIED)).toBe('same');
    // A part written after the reply, for messages it was sent whole.
    expect(compareSummary([part(1, 4), part(5, 4, later)], 4, REPLIED)).toBe('same');
    expect(compareSummary([part(1, 4, later)], 4, REPLIED)).toBe('changed');
    expect(compareSummary([part(1, 8)], 4, REPLIED)).toBe('changed');
    expect(compareSummary([part(1, 2)], 4, REPLIED)).toBe('changed');
    expect(compareSummary([], 4, REPLIED)).toBe('gone');
  });
});

describe('HistoryNotice', () => {
  it('is not a button when nothing was summarised', () => {
    render(<HistoryNotice use={{ summarized: 0, dropped: 3 }} conversationId="c1" />);

    expect(screen.getByText('Los 3 mensajes más antiguos no se han enviado')).toBeInTheDocument();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });

  it('shows the summary as plain text, never as HTML or Markdown', async () => {
    const hostile = '<img src=x onerror=alert(1)> **negrita** [enlace](https://evil.test)';
    serve([part(1, 4, { text: hostile })]);
    await openNotice();

    expect(await screen.findByText(hostile)).toBeInTheDocument();
    expect(screen.queryByRole('img')).not.toBeInTheDocument();
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
    expect(screen.queryByText(/Ha cambiado|ya no existe/)).not.toBeInTheDocument();
    expect(getHistorySummary).toHaveBeenCalledWith('c1', expect.any(AbortSignal));
  });

  it('discards it', async () => {
    serve([part(1, 4)]);
    vi.mocked(discardHistorySummary).mockResolvedValue();
    const user = await openNotice();
    await user.click(await screen.findByRole('button', { name: 'Descartar resumen' }));

    expect(discardHistorySummary).toHaveBeenCalledWith('c1');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });

  it('stays open if discarding fails', async () => {
    serve([part(1, 4)]);
    vi.mocked(discardHistorySummary).mockRejectedValue(new Error('x'));
    const user = await openNotice();
    const discard = await screen.findByRole('button', { name: 'Descartar resumen' });
    await user.click(discard);

    expect(notifyError).toHaveBeenCalled();
    expect(discard).toBeEnabled();
  });

  it('says when it changed, is gone or is switched off', async () => {
    serve([part(1, 8)], { enabled: false });
    await openNotice();
    expect(await screen.findByText(/Ha cambiado desde esta respuesta/)).toBeInTheDocument();
    expect(screen.getByText(/Los resúmenes están desactivados/)).toBeInTheDocument();
  });

  it('has nothing to discard when it no longer exists', async () => {
    serve([]);
    await openNotice();
    expect(await screen.findByText(/ya no existe/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Descartar resumen' })).not.toBeInTheDocument();
  });

  it('says so if it cannot be loaded', async () => {
    vi.mocked(getHistorySummary).mockRejectedValue(new Error('x'));
    await openNotice();
    expect(await screen.findByText('No se pudo cargar el resumen.')).toBeInTheDocument();
    expect(notifyError).toHaveBeenCalled();
  });
});
