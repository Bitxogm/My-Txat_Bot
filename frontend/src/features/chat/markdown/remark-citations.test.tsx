/// <reference types="node" />
// The shared cases live outside frontend/ (Docker builds it alone), so they are read from disk
// instead of imported; the path is relative to frontend/, where Vitest runs.
import { readFileSync } from 'node:fs';
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { Markdown } from './markdown';

interface CitationCase {
  name: string;
  text: string;
  sent: number[];
  cited: number[];
  invalid: number[];
}

const { cases } = JSON.parse(readFileSync('../evals/citation-cases.json', 'utf8')) as {
  cases: CitationCase[];
};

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

  it('renders tolerant variants with the canonical [n]', async () => {
    const { container } = render(
      <Markdown
        content={'A [1, 2]. B [FRAGMENTO 2]. C [fragmento n=1]. D [1, 7].'}
        citations={citations}
      />,
    );

    await screen.findAllByTitle(/^\[\d\]/);
    const marks = [...container.querySelectorAll('sup.citation')];
    expect(marks.map((m) => m.textContent)).toEqual(['[1]', '[2]', '[2]', '[1]', '[1]']);
    expect(container.textContent).toContain('D [1][7].');
  });

  it('escapes the label in title', async () => {
    const evil = '<img src=x onerror="alert(1)">';
    const { container } = render(
      <Markdown content="Dato [1]." citations={[{ n: 1, label: evil }]} />,
    );

    const mark = await screen.findByTitle(evil);
    expect(mark.tagName).toBe('SUP');
    expect(container.querySelector('img')).toBeNull();
    expect(mark.innerHTML).toBe('[1]');
  });

  describe.each(cases)('shared case $name', ({ name, text, sent, cited, invalid }) => {
    it('marks exactly the cited numbers', async () => {
      const started = performance.now();
      const { container } = render(
        <Markdown
          content={text}
          citations={sent.map((n) => ({ n, label: `[${n}] fuente ${n}` }))}
        />,
      );

      await screen.findByText((_, el) => el?.tagName === 'P');
      const marks = [...container.querySelectorAll('[data-citation]')].map((m) =>
        Number(m.getAttribute('data-citation')),
      );
      expect([...new Set(marks)]).toEqual(cited);
      for (const n of invalid) {
        expect(container.textContent).toContain(`[${n}]`);
        expect(container.querySelector(`[data-citation="${n}"]`)).toBeNull();
      }
      if (name === 'redos') expect(performance.now() - started).toBeLessThan(1000);
    });
  });
});
