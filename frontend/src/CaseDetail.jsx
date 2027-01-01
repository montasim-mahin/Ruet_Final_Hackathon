import React, { useState } from 'react';
import { call, casePath } from './api';
import Handling, { understoodFrom } from './Handling';
import { actorOf, caseState, caseType, clock, freezeState, isUnsure, stepName, stepText, taka, usd, withTaka } from './format';
import { linkTo, useLive, useSession } from './hooks';
import MoneyMap from './MoneyMap';
import { Actor, Loading, Notice, Table, Tag } from './ui';

const TEST_RUN = 'test::';
const DOCUMENT_ID = /^[A-Z]{2}-[A-Z]\d+$/;

export default function CaseDetail({ runUid, caseId }) {
  const path = casePath({ run_uid: runUid, case_id: caseId });
  const { data, error, reload } = useLive(path);
  return <Loading data={data} error={error}>{data && <Detail {...data} path={path} reload={reload} />}</Loading>;
}

function Detail({ path, reload, ...record }) {
  const { case: c, messages, steps, freezes, ledger, linked_cases: linked, honest_accounts: honest = [], corrections } = record;
  const test = c.run_uid.startsWith(TEST_RUN);
  const [label, tone] = caseState(c);
  const used = steps.filter((s) => s.step_type === 'CORRECTION_USED');
  return (
    <article className="detail">
      <header>
        <a className={test ? '' : 'back'} href={test ? linkTo('test', c.run_uid.slice(TEST_RUN.length)) : linkTo('cases')}>{test ? 'Back to the test' : 'All cases'}</a>
        <h2>{c.case_id} <small>{caseType(c.case_type)}, {test ? 'test' : 'run'} {c.run_id}</small></h2>
        <Tag tone={tone}>{label}</Tag> {isUnsure(c) && <Tag tone="warn">Unsure</Tag>}
      </header>
      {c.view === 'PARTNER' && (
        <p className="note">
          Your bank is part of this money trail, so you see the path, the freezes and the reasons. The customer belongs to {c.caller_bank}; their
          identity, words and files stay with that bank.
        </p>
      )}
      <dl className="facts">
        <div><dt>Stolen</dt><dd>{taka(c.traced_stolen_amount)}</dd></div>
        <div><dt>Frozen</dt><dd>{taka(c.frozen_amount)}</dd></div>
        <div><dt>Banks</dt><dd>{c.involved_banks.join(', ')}</dd></div>
        <div><dt>AI cost</dt><dd>{usd(c.llm_cost_usd)}</dd></div>
      </dl>
      {c.uncertainty_reason && (
        <div className="unsure">
          <p><strong>Unsure about:</strong> {c.uncertainty_reason}</p>
          {c.what_would_change && <p><strong>What would settle it:</strong> {c.what_would_change}</p>}
        </div>
      )}
      {used.map((s) => <p key={s.id} className="learned"><strong>Learned from an officer.</strong> {s.summary}</p>)}

      {c.view === 'FULL' && (
        <section>
          <h3>How the AI handled it</h3>
          <Handling understood={understoodFrom(record)} record={record} done={c.status !== 'OPEN'} />
        </section>
      )}

      <section>
        <h3>Where the money went</h3>
        <MoneyMap ledger={ledger} freezes={freezes} honest={honest} />
      </section>

      {freezes.length > 0 && (
        <section>
          <h3>Freezes</h3>
          <Table head={['Account', 'Amount', 'Kind', 'State', 'Allowed by', 'Evidence']}>
            {freezes.map((f) => {
              const [state, stateTone] = freezeState(f.status);
              return (
                <tr key={f.freeze_id}>
                  <td>{f.account_id}</td><td className="num">{taka(f.amount)}</td><td>{f.kind === 'TEMPORARY' ? 'Temporary' : 'Permanent'}</td>
                  <td><Tag tone={stateTone}>{state}</Tag></td><td><Reference id={f.basis_doc} /></td>
                  <td>{JSON.parse(f.evidence_json || '[]').join(', ')}</td>
                </tr>
              );
            })}
          </Table>
        </section>
      )}

      {linked.length > 0 && (
        <section>
          <h3>Other victims of the same account</h3>
          <ul className="plain">
            {linked.map((l) => (
              <li key={`${l.case_id}${l.criminal_account_id}`}>
                {l.can_open ? <a href={linkTo('cases', c.run_uid, l.case_id)}>{l.case_id}</a> : l.case_id}{' '}
                ({l.caller_bank}): {taka(l.amount)} reached {l.criminal_account_id}
              </li>
            ))}
          </ul>
        </section>
      )}

      {messages.length > 0 && (
        <section>
          <h3>What the caller wrote</h3>
          {messages.map((m) => <blockquote key={m.message_id}><small>{clock(m.at)}, {m.message_id}</small>{m.text_summary}</blockquote>)}
        </section>
      )}
      {c.status !== 'OPEN' && (
        <section>
          <h3>How it ended</h3>
          <h4>Report to the bank</h4><p>{withTaka(c.report_to_bank)}</p>
          {c.view === 'FULL' && <><h4>Message to the caller</h4><p>{withTaka(c.message_to_caller)}</p></>}
        </section>
      )}

      <section>
        <h3>Every step</h3>
        <ol className="steps">{steps.map((s) => <Step key={s.id} step={s} />)}</ol>
      </section>

      <Corrections list={corrections} path={path} reload={reload} />
    </article>
  );
}

const Reference = ({ id }) => (DOCUMENT_ID.test(id) ? <a href={linkTo('documents', id)}>{id}</a> : id || null);

function Step({ step }) {
  const hasRecord = Object.keys(step.result).length > 0;
  return (
    <li>
      <time>{clock(step.at)}</time>
      <div>
        <strong>{stepName(step.step_type)}</strong> <Actor who={actorOf(step.step_type)} />
        <p>{stepText(step)}</p>
        {step.uncertainty && <p className="doubt">Unsure: {step.uncertainty}</p>}
        {(step.basis_doc || step.evidence.length > 0) && (
          <p className="proof">
            {step.basis_doc && <>Rule <Reference id={step.basis_doc} /> </>}
            {step.evidence.length > 0 && <>Evidence {step.evidence.join(', ')}</>}
          </p>
        )}
        {hasRecord && <details><summary>Full record</summary><pre>{JSON.stringify(step.result, null, 2)}</pre></details>}
      </div>
    </li>
  );
}

function Corrections({ list, path, reload }) {
  const { token } = useSession();
  const [wrong, setWrong] = useState('');
  const [note, setNote] = useState('');
  const [error, setError] = useState('');

  const submit = async (e) => {
    e.preventDefault();
    try {
      await call(`${path}/correction`, { token, method: 'POST', body: { wrong_decision: wrong, correction_note: note } });
      setWrong('');
      setNote('');
      setError('');
      reload();
    } catch (err) {
      setError(err.message);
    }
  };

  return (
    <section>
      <h3>Was a decision wrong?</h3>
      <p className="quiet">The AI reads your correction in later, similar cases of your bank, and shows there that it used it.</p>
      {list.map((c) => (
        <blockquote key={c.id}><small>{c.officer_user} ({c.bank})</small><strong>{c.wrong_decision}</strong><br />{c.correction_note}</blockquote>
      ))}
      <form onSubmit={submit}>
        <label>Which decision was wrong?<input value={wrong} maxLength={500} onChange={(e) => setWrong(e.target.value)} required /></label>
        <label>Why, and what should happen next time?
          <textarea rows={3} value={note} maxLength={1000} onChange={(e) => setNote(e.target.value)} required />
        </label>
        <Notice error={error} />
        <button className="primary">Save correction</button>
      </form>
    </section>
  );
}
