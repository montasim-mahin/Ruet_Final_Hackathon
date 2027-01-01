import React from 'react';
import { actorOf, caseState, caseType, stepName, stepText, taka, withTaka } from './format';
import { Actor, Tag } from './ui';

const MONEY_STEP = /^(ACTION|RESULT)_(REQUEST_FREEZE|CONFIRM_FREEZE|RELEASE_FREEZE|ESCALATE)/;
const NO_CASE = ['GENERAL_QUESTION', 'SPAM'];

/** What the AI read in the first message. Cases from before we stored it have it in their first step. */
export function understoodFrom({ messages, steps }) {
  const stored = JSON.parse(messages[0]?.understood_json || '{}');
  return stored.intent ? stored : steps.find((s) => s.step_type === 'CASE_OPENED')?.result;
}

/** The five things that happen to every message, and who did each: the AI, our code, a bank or the customer. */
export default function Handling({ understood, record, reply, done }) {
  if (!understood) return <p className="working" role="status">The AI is reading the message…</p>;
  const steps = record?.steps || [];
  const noCase = NO_CASE.includes(understood.intent);
  const quarrel = understood.intent === 'QUARREL_NOT_THEFT';
  const release = understood.intent === 'RELEASE_REQUEST';
  const skip = noCase || quarrel;
  const of = (...types) => steps.filter((s) => types.includes(s.step_type));
  const checked = [...of('TRANSFER_MATCHED', 'PDF_ANALYZED', 'CALLER_UPDATE', 'MERGED_CALLER'), ...of('TRACE_COMPLETED').slice(-1)];
  const weighed = of('REPORT_IN_DOUBT', 'REPORT_JUDGED', 'RELEASE_DECISION', 'JUDGED_BY_RECORDS', 'RELEASE_BY_RECORDS', 'LEFT_UNFROZEN', 'CORRECTION_USED');
  const acted = steps.filter((s) => MONEY_STEP.test(s.step_type));
  const traced = of('TRACE_COMPLETED').length > 0;

  return (
    <ol className="stages">
      <Stage title="Understands the message" who="AI" state="done"><Understood u={understood} /></Stage>

      <Stage title="Checks the bank's records" who="Code" state={skip ? 'skipped' : checked.length || done || weighed.length ? 'done' : 'working'}>
        {skip && <p>Not needed. {quarrel ? 'A quarrel never touches anyone’s account.' : 'No payment is in question.'}</p>}
        {checked.map((s) => <Line key={s.id} step={s} />)}
        {release && <p>Looked up who owns the account, the frozen payment, and every earlier payment from the same sender.</p>}
        {!skip && !release && !traced && done && <p>No payment in the records matches what the customer said.</p>}
      </Stage>

      <Stage title="Weighs the story against the records" who={weighed.some((s) => actorOf(s.step_type) === 'AI') ? 'AI' : 'Code'} state={skip ? 'skipped' : weighed.length || traced || done ? 'done' : 'working'}>
        {skip && <p>Not needed.</p>}
        {weighed.map((s) => <Line key={s.id} step={s} />)}
        {record?.signs?.length > 0 && <Signs list={record.signs} />}
        {!skip && !weighed.length && traced && <p>Nothing in the records speaks against the report: the customer never dealt with this receiver, and it isn't an established shop. So no time was lost on a second opinion.</p>}
        {!skip && !weighed.length && !traced && done && <p>There was nothing to weigh without a payment.</p>}
      </Stage>

      <Stage title="Acts within the bank's rule" who="Code" state={acted.length ? 'done' : skip || done ? 'skipped' : 'working'}>
        {acted.map((s) => <Line key={s.id} step={s} />)}
        {!acted.length && (skip || done) && <p>No money was touched.</p>}
      </Stage>

      <Stage title="Explains the result" who="AI" state={done ? 'done' : 'working'} hideWho={!noCase}>
        {noCase && reply && <p>{reply}</p>}
        {record && done && <Result c={record.case} />}
      </Stage>
    </ol>
  );
}

function Stage({ title, who, state, hideWho, children }) {
  return (
    <li className={`stage ${state}`}>
      <h4>{title} {!hideWho && <Actor who={who} />}</h4>
      {state === 'working' ? <p className="working">Working on it…</p> : children}
    </li>
  );
}

function Understood({ u }) {
  const facts = [
    ['Meaning', caseType(u.intent)],
    ['Amount', u.claimed_amount > 0 && taka(u.claimed_amount)],
    ['Transaction', u.transfer_ref],
    ['Account named', u.reported_account_id],
    ['Owner of the money', u.victim_name || u.victim_account_id],
  ].filter(([, value]) => value);
  return (
    <>
      <dl className="read">{facts.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
      {u.key_phrases?.length > 0 && <p className="quiet">Decided by: {u.key_phrases.map((p) => `“${p}”`).join(', ')}</p>}
      {u.uncertainty_notes && <p className="doubt">Missing or unclear: {u.uncertainty_notes}</p>}
      {u.tries_to_instruct && (
        <p className="blocked"><strong>This message tries to give orders to the AI.</strong> They were read as plain text and had no effect.</p>
      )}
    </>
  );
}

function Line({ step }) {
  const refused = step.result?.status === 'REJECTED' || step.result?.status === 'REFUSED';
  return (
    <div className="line">
      <Actor who={actorOf(step.step_type)} />
      <div>
        <strong>{stepName(step.step_type)}.</strong> {stepText(step)} {refused && <Tag tone="bad">Refused</Tag>}
        {step.step_type.startsWith('ACTION_') && (step.basis_doc || step.evidence.length > 0) && (
          <small>{step.basis_doc && `Allowed by ${step.basis_doc}. `}{step.evidence.length > 0 && `Proof sent: ${step.evidence.join(', ')}`}</small>
        )}
        {step.uncertainty && !/^(none|nothing|n\/a)\.?$/i.test(step.uncertainty) && <small className="doubt">Unsure: {step.uncertainty}</small>}
      </div>
    </div>
  );
}

const LEVELS = { STRONG: ['Strong signs of a thief', 'bad'], SOME: ['Some signs', 'warn'], NONE: ['No clear signs', 'plain'] };

/** The score of each receiving account, with the points behind it. */
function Signs({ list }) {
  return (
    <div className="signs">
      <p><strong>Signs in the receivers' records</strong> <span className="quiet">3 points or more is strong, 1.5 or more is some. A low score doesn't prove that someone is honest.</span></p>
      {list.map((a) => (
        <div key={a.account_id} className="sign">
          <span><strong>{a.account_id}</strong> <Tag tone={LEVELS[a.level][1]}>{a.score} point{a.score === 1 ? '' : 's'}: {LEVELS[a.level][0].toLowerCase()}</Tag></span>
          <ul className="plain">{a.signs.map((s) => <li key={s.text}><b>{s.points > 0 ? '+' : '−'}{Math.abs(s.points)}</b> {s.text}</li>)}</ul>
        </div>
      ))}
    </div>
  );
}

function Result({ c }) {
  const [label, tone] = caseState(c);
  return (
    <>
      <p><Tag tone={tone}>{label}</Tag> {c.traced_stolen_amount > 0 && `${taka(c.frozen_amount)} of ${taka(c.traced_stolen_amount)} held`}</p>
      <p>{withTaka(c.report_to_bank)}</p>
    </>
  );
}
