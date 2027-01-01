import React from 'react';
import { Table } from './ui';

const inline = (text) => text.split(/\*\*(.+?)\*\*/g).map((part, i) => (i % 2 ? <strong key={i}>{part}</strong> : part));
const cells = (line) => line.split('|').slice(1, -1).map((c) => c.trim());

/** The little Markdown that the bank documents use: headings, bold and tables. */
export default function Markdown({ text }) {
  const blocks = text.trim().split(/\n\s*\n/);
  return (
    <div className="document">
      {blocks.map((block, i) => {
        const heading = block.match(/^(#+)\s+(.*)$/);
        if (heading) return heading[1].length === 1 ? null : <h3 key={i}>{inline(heading[2])}</h3>; // the page shows the title
        const lines = block.split('\n');
        if (lines.length > 2 && lines.every((l) => l.trim().startsWith('|'))) {
          const [head, , ...rows] = lines.map((l) => cells(l.trim()));
          return <Table key={i} head={head}>{rows.map((row, r) => <tr key={r}>{row.map((c, n) => <td key={n}>{inline(c)}</td>)}</tr>)}</Table>;
        }
        return <p key={i}>{inline(block)}</p>;
      })}
    </div>
  );
}
