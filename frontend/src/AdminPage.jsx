import React, { useState } from 'react';
import { call } from './api';
import { clock, plainWords, stepName, stepText, taka, usd } from './format';
import { linkTo, useLive, useSession } from './hooks';
import { Loading, Notice, Table, Tag } from './ui';

const STATUS_TONE = { APPROVED: 'good', PENDING: 'warn', SUSPENDED: 'bad' };
const CaseLink = ({ row }) => (row.case_id ? <a href={linkTo('cases', row.run_uid, row.case_id)}>{row.run_id} {row.case_id}</a> : row.run_id);

export default function AdminPage() {
  const { token } = useSession();
  const { data, error, reload } = useLive('/api/admin/overview');
  const [problem, setProblem] = useState('');
  const change = async (username, action) => {
    try {
      await call(`/api/admin/banks/${encodeURIComponent(username)}/${action}`, { token, method: 'POST' });
      setProblem('');
      reload();
    } catch (e) {
      setProblem(e.message);
    }
  };
  return <Loading data={data} error={error}>{data && <Overview data={data} change={change} problem={problem} />}</Loading>;
}

function Overview({ data, change, problem }) {
  return (
    <>
      <section className="panel">
        <h2>Bank accounts</h2>
        <p className="quiet">Suspending closes a bank's portal. The AI keeps working on its cases.</p>
        <Notice error={problem} />
        <Table head={['Username', 'Bank', 'Status', '']}>
          {data.banks.map((b) => (
            <tr key={b.username}>
              <td>{b.username}</td><td>{b.bank}</td><td><Tag tone={STATUS_TONE[b.status]}>{plainWords(b.status)}</Tag></td>
              <td>{b.status === 'APPROVED'
                ? <button className="danger" onClick={() => change(b.username, 'suspend')}>Suspend</button>
                : <button className="primary" onClick={() => change(b.username, 'approve')}>Approve</button>}</td>
            </tr>
          ))}
        </Table>
      </section>
      <section className="panel">
        <h2>Runs and AI cost</h2>
        <p><strong className="big">{usd(data.total_llm_cost_usd)}</strong> in total, for {data.llm_calls} AI calls and {data.total_tokens.toLocaleString('en-IN')} tokens. Each case shows its own cost.</p>
        <Table head={['Run', 'State', 'Cases', 'Still open', 'AI cost']}>
          {data.runs.map((r) => (
            <tr key={r.run_uid}>
              <td>{r.run_id}</td><td><Tag tone={r.status === 'ENDED' ? 'plain' : 'info'}>{plainWords(r.status)}</Tag></td>
              <td className="num">{r.cases}</td><td className="num">{r.open_cases}</td><td className="num">{usd(r.cost_usd)}</td>
            </tr>
          ))}
        </Table>
      </section>
      <section className="panel">
        <h2>What failed</h2>
        {data.failures.length ? (
          <Table head={['Case', 'What', 'Account', 'Result', 'Reason']}>
            {data.failures.map((f, i) => (
              <tr key={i}>
                <td><CaseLink row={f} /></td><td>{plainWords(f.what)}</td><td>{f.account_id}{f.amount ? `, ${taka(f.amount)}` : ''}</td>
                <td><Tag tone="bad">{plainWords(f.status)}</Tag></td><td>{plainWords(f.reason)}</td>
              </tr>
            ))}
          </Table>
        ) : <p className="quiet">Nothing has failed.</p>}
      </section>
      <section className="panel">
        <h2>Latest activity at every bank</h2>
        <Table head={['Time', 'Case', 'Bank', 'Step', 'Details']}>
          {data.activity.map((s) => (
            <tr key={s.id}><td>{clock(s.at)}</td><td><CaseLink row={s} /></td><td>{s.caller_bank}</td><td>{stepName(s.step_type)}</td><td>{stepText(s)}</td></tr>
          ))}
        </Table>
      </section>
    </>
  );
}
