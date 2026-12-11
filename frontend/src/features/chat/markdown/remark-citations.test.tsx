import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { Markdown } from './markdown';

const citations = [
  { n: 1, label: '[1] hacktricks · FTP' },
  { n: 2, label: '[2] Tu corrección' },
];

describe('citations', () => {
  it('marks the [n] of fragments that were sent, and only those', async () => {
    const { container } = render(
      <Markdown content={'Usa vsftpd [1] y -sV [2]. Inventada [7].'} citations={citations} />,
    );

    const marks = await screen.findAllByTitle(/^\[\d\]/);
    expect(marks.map((m) => m.textContent)).toEqual(['[1]', '[2]']);
    expect(marks[0].tagName).toBe('SUP');
    expect(container.textContent).toContain('Inventada [7].');
  });

  it('leaves code alone', async () => {
    const { container } = render(
      <Markdown content={'`arr[1]`\n\n```\nx[1]\n```'} citations={citations} />,
    );

    await screen.findByText('arr[1]');
    expect(container.querySelector('sup')).toBeNull();
  });

  it('without sources nothing changes', async () => {
    const { container } = render(<Markdown content="Texto [1]" />);

    await screen.findByText('Texto [1]');
    expect(container.querySelector('sup')).toBeNull();
  });
});
