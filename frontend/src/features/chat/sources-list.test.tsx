import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { RagSource } from '@/lib/api';
import { SourcesList } from './sources-list';

const sources: RagSource[] = [
  {
    n: 1,
    source: 'hacktricks',
    label: 'Hack Tricks',
    visibility: 'public',
    path: 'ftp.md',
    heading: 'FTP > vsftpd',
    url: 'https://book.hacktricks.wiki/en/ftp.html',
  },
  {
    n: 2,
    source: 'corrections',
    label: 'corrections',
    visibility: 'private',
    path: '42',
    heading: '',
    url: '',
  },
  {
    n: 3,
    source: 'notas',
    label: 'notas',
    visibility: 'private',
    path: 'a.md',
    heading: 'X',
    url: 'javascript:x',
  },
];

describe('SourcesList', () => {
  it('lists every source, folded, with links only where safe', async () => {
    const onOpenCorrection = vi.fn();
    render(<SourcesList sources={sources} onOpenCorrection={onOpenCorrection} />);

    const summary = screen.getByText('Fuentes (3)');
    expect(summary.closest('details')?.open).toBe(false);
    await userEvent.click(summary);

    const link = screen.getByRole('link', { name: /Hack Tricks/ });
    expect(link.getAttribute('href')).toBe('https://book.hacktricks.wiki/en/ftp.html');
    expect(link.getAttribute('rel')).toBe('noopener noreferrer');
    expect(screen.queryByRole('link', { name: /notas/ })).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: 'Tu corrección' }));
    expect(onOpenCorrection).toHaveBeenCalledWith(42);
  });

  it('shows nothing without sources', () => {
    const { container } = render(<SourcesList sources={[]} />);

    expect(container.innerHTML).toBe('');
  });
});
