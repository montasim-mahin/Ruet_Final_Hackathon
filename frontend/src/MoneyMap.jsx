import React from 'react';
import { clock, taka } from './format';
import { Table } from './ui';

const BOX = { w: 160, h: 64 };
const STEP = { x: 262, y: 88 };
const PAD = 2;
const SMALLEST = 0.75; // below this the text is too small, so the map scrolls
const LIVE = ['ACTIVE', 'UNDER_REVIEW'];

/** Accounts as boxes in columns by distance from the victim. Each cash-out is its own box. */
function layOut(ledger, freezes) {
  const nodes = new Map();
  const edges = new Map();
  const node = (key, account, bank, depth) => {
    if (!nodes.has(key)) nodes.set(key, { key, account, bank, depth, received: 0, passedOn: 0 });
    return nodes.get(key);
  };
  [...ledger].sort((a, b) => a.hop - b.hop).forEach((h) => {
    const cash = h.to_bank === 'CASH';
    const from = node(h.from_account, h.from_account, h.from_bank, h.hop - 1);
    const to = node(cash ? `cash ${h.from_account}` : h.to_account, cash ? 'Cash' : h.to_account, h.to_bank, Math.max(h.hop, from.depth + 1));
    from.passedOn += h.tainted_amount;
    to.received += h.tainted_amount;
    const key = `${from.key}>${to.key}`;
    const edge = edges.get(key) || { key, from, to, amount: 0, count: 0 };
    edge.amount += h.tainted_amount;
    edge.count += 1;
    edges.set(key, edge);
  });
  const columns = [];
  nodes.forEach((n) => {
    n.frozen = freezes.filter((f) => f.account_id === n.account && LIVE.includes(f.status)).reduce((sum, f) => sum + f.amount, 0);
    n.row = (columns[n.depth] ||= []).push(n) - 1;
    n.x = PAD + n.depth * STEP.x;
    n.y = PAD + n.row * STEP.y;
  });
  return { nodes: [...nodes.values()], edges: [...edges.values()], columns };
}

function fate(n, honest) {
  if (n.bank === 'CASH') return ['bad', `${taka(n.received)} cashed out`];
  if (honest.includes(n.account)) return ['plain', 'Honest, left alone'];
  if (!n.received) return ['source', 'Victim'];
  const loose = n.received - n.passedOn - n.frozen;
  if (n.frozen && loose <= 0) return ['good', `${taka(n.frozen)} frozen`];
  if (n.frozen) return ['warn', `${taka(n.frozen)} frozen, ${taka(loose)} not`];
  return loose > 0 ? ['warn', `${taka(loose)} not frozen`] : ['plain', 'Passed it all on'];
}

export default function MoneyMap({ ledger, freezes, honest }) {
  if (!ledger.length) return <p className="quiet">No stolen money has been traced in this case.</p>;
  const { nodes, edges, columns } = layOut(ledger, freezes);
  const width = PAD * 2 + (columns.length - 1) * STEP.x + BOX.w;
  const height = PAD * 2 + (Math.max(...columns.map((c) => c?.length || 0)) - 1) * STEP.y + BOX.h;
  const most = Math.max(...edges.map((e) => e.amount));
  const summary = ledger.map((h) => `${taka(h.tainted_amount)} from ${h.from_account} to ${h.to_account}`).join('; ');

  return (
    <>
      <div className="scroll">
        <svg className="map" style={{ maxWidth: width, minWidth: width * SMALLEST }} viewBox={`0 0 ${width} ${height}`} role="img" aria-label={summary}>
          {edges.map((e) => {
            const [x1, y1, x2, y2] = [e.from.x + BOX.w, e.from.y + BOX.h / 2, e.to.x, e.to.y + BOX.h / 2];
            const mid = (x1 + x2) / 2;
            return (
              <g key={e.key}>
                <path className="flow" d={`M${x1},${y1} C${mid},${y1} ${mid},${y2} ${x2},${y2}`} strokeWidth={2 + (8 * e.amount) / most} />
                <text className="amount" x={x2 - 10} y={y2 - 9} textAnchor="end">{taka(e.amount)}{e.count > 1 ? ` (${e.count}×)` : ''}</text>
              </g>
            );
          })}
          {nodes.map((n) => {
            const [tone, text] = fate(n, honest);
            return (
              <g key={n.key} className={`account ${tone}`} transform={`translate(${n.x},${n.y})`}>
                <rect width={BOX.w} height={BOX.h} rx="6" />
                <text className="id" x="12" y="25">{n.account}</text>
                {n.bank !== 'CASH' && <text className="bank" x={BOX.w - 12} y="25" textAnchor="end">{n.bank}</text>}
                <text className="fate" x="12" y="48">{text}</text>
              </g>
            );
          })}
        </svg>
      </div>
      <details>
        <summary>Transfers in this map</summary>
        <Table head={['Time', 'Transfer', 'From', 'To', 'Stolen part']}>
          {ledger.map((h) => (
            <tr key={h.transfer_ref}>
              <td>{clock(h.at)}</td><td>{h.transfer_ref}</td><td>{h.from_account}</td><td>{h.to_account}</td><td className="num">{taka(h.tainted_amount)}</td>
            </tr>
          ))}
        </Table>
      </details>
    </>
  );
}
