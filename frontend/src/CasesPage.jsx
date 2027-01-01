import React, { useState } from 'react';
import CaseDetail from './CaseDetail';
import { caseState, caseType, isUnsure, taka, usd } from './format';
import { linkTo, useLive } from './hooks';
import { Loading, Tag } from './ui';

const FILTERS = {
  all: ['All', () => true],
  attention: ['Urgent or unsure', (c) => c.urgent || isUnsure(c) || ['LOST', 'PARTIAL'].includes(c.outcome)],
  open: ['Open', (c) => c.status === 'OPEN'],
};

export default function CasesPage({ runUid, caseId }) {
  const { data, error } = useLive('/api/portal/cases');
  const [filter, setFilter] = useState('all');
  const all = data?.cases || [];
  const shown = all.filter(FILTERS[filter][1]);
  const runs = [...new Map(shown.map((c) => [c.run_uid, c])).values()];

  return (
    <div className={`split ${caseId ? 'has-detail' : ''}`}>
      <aside className="panel list">
        <div className="filters" role="group" aria-label="Filter cases">
          {Object.entries(FILTERS).map(([key, [label, test]]) => (
            <button key={key} aria-pressed={filter === key} onClick={() => setFilter(key)}>{label} {all.filter(test).length}</button>
          ))}
        </div>
        <Loading data={data} error={error} empty={!shown.length && (all.length ? 'No case matches this filter.' : 'No cases yet. They appear here as customers write.')}>
          {runs.map((run) => (
            <section key={run.run_uid}>
              <h3>Run {run.run_id} {run.run_status !== 'ENDED' && <Tag tone="info">Live</Tag>}</h3>
              {shown.filter((c) => c.run_uid === run.run_uid).map((c) => <CaseLink key={c.case_id} c={c} open={c.run_uid === runUid && c.case_id === caseId} />)}
            </section>
          ))}
        </Loading>
      </aside>
      <div className="panel">
        {caseId ? <CaseDetail key={`${runUid}/${caseId}`} runUid={runUid} caseId={caseId} /> : <p className="quiet">Choose a case to follow it step by step.</p>}
      </div>
    </div>
  );
}

function CaseLink({ c, open }) {
  const [label, tone] = caseState(c);
  return (
    <a className="case" href={linkTo('cases', c.run_uid, c.case_id)} aria-current={open || undefined}>
      <span><strong>{c.case_id}</strong> {caseType(c.case_type)}, {c.caller_bank}</span>
      <span><Tag tone={tone}>{label}</Tag> {isUnsure(c) && <Tag tone="warn">Unsure</Tag>}</span>
      <small>{c.traced_stolen_amount > 0 && `${taka(c.frozen_amount)} of ${taka(c.traced_stolen_amount)} frozen, `}AI {usd(c.llm_cost_usd)}</small>
    </a>
  );
}
