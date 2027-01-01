import React, { useEffect, useRef, useState } from 'react';
import { call } from './api';
import { EXAMPLES } from './examples';
import { caseType, clock, plainWords, taka, usd, withTaka } from './format';
import Handling from './Handling';
import { linkTo, useLive, useSession } from './hooks';
import MoneyMap from './MoneyMap';
import { Actor, Loading, Notice, Table } from './ui';

const FOLLOW_MS = 900;
const CALLER_BANKS = { BCB: 'Byte City Bank', DOEL: 'Doel Wallet', NEON: 'Neon Bank', OHB: 'Old Harbour Bank' };
const BANKS = { ...CALLER_BANKS, SKY: 'Skyline Bank' };
const PARTIES = { STRANGER: 'Someone new to this customer', KNOWN: 'Someone they paid before', SHOP: 'A shop they buy from' };
const QUESTIONS = {
  TRANSACTION_ID: 'Do you have the transaction id of the payment? It starts with TX-.',
  AMOUNT_AND_TIME: 'How much was taken, and at about what time?',
  HOW_IT_HAPPENED: 'What happened? Please tell us in your own words.',
  POLICE_REPORT: 'The bank needs a police report (GD) for this amount. Can you send it as a PDF?',
  SOURCE_OF_MONEY: 'Where did the frozen money come from?',
};

const readPdf = (file) => new Promise((resolve, reject) => {
  const reader = new FileReader();
  reader.onload = () => resolve({ name: file.name, data: reader.result.split(',')[1] || '' });
  reader.onerror = () => reject(new Error(`${file.name} could not be read`));
  reader.readAsDataURL(file);
});

export default function LabPage({ testId }) {
  return (
    <>
      <section className="intro">
        <h2>Test the AI with your own message</h2>
        <p>
          Write as a customer and watch every step. The AI and the rules are the same ones that handle real cases. Only the bank records
          here are simulated, and you choose them. Nothing here touches a real case.
        </p>
        <ul className="who-does-what">
          <li><Actor who="AI" /> reads, and weighs a story</li>
          <li><Actor who="Code" /> checks facts and rules, and is the only one that can send a freeze</li>
          <li><Actor who="Bank" /> accepts or refuses</li>
          <li><Actor who="Customer" /> is you</li>
        </ul>
      </section>
      <div className="lab">
        <Composer />
        {testId ? <Test key={testId} id={testId} /> : <div><HowItWorks /><Earlier /></div>}
      </div>
    </>
  );
}

function Composer() {
  const { token } = useSession();
  const [picked, setPicked] = useState(0);
  const [scene, setScene] = useState(EXAMPLES[0].scene);
  const [text, setText] = useState(EXAMPLES[0].text);
  const [files, setFiles] = useState([]);
  const [round, setRound] = useState(0); // a new key empties the file field
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const pick = (i) => {
    setPicked(i);
    setScene(EXAMPLES[i].scene);
    setText(EXAMPLES[i].text);
    setFiles([]);
    setRound(round + 1);
    setError('');
  };
  const send = async (e) => {
    e.preventDefault();
    setBusy(true);
    setError('');
    try {
      const body = { scene, text, files: await Promise.all(files.map(readPdf)) };
      const { id } = await call('/api/lab/tests', { token, method: 'POST', body });
      window.location.hash = linkTo('test', id);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="panel composer" onSubmit={send}>
      <h3>Pick an example, then change anything</h3>
      <div className="examples">
        {EXAMPLES.map((x, i) => (
          <button type="button" key={x.name} aria-pressed={i === picked} onClick={() => pick(i)}>{x.name}</button>
        ))}
      </div>
      <p className="quiet">{EXAMPLES[picked].about}</p>
      <label>The customer's message
        <textarea rows={4} value={text} maxLength={3000} onChange={(e) => setText(e.target.value)} required placeholder="Bangla, Banglish or English" />
      </label>
      <label>PDF files <span className="optional">optional, for example a police report</span>
        <input key={round} type="file" accept="application/pdf" multiple onChange={(e) => setFiles([...e.target.files].slice(0, 3))} />
      </label>
      <Records scene={scene} setScene={setScene} />
      <Notice error={error} />
      <button className="primary wide" disabled={busy || !text.trim()}>{busy ? 'Sending…' : 'Send as the customer'}</button>
    </form>
  );
}

function Records({ scene, setScene }) {
  const { token } = useSession();
  const [records, setRecords] = useState(null);
  const [error, setError] = useState('');
  const out = scene.situation === 'PAID_OUT';
  const set = (field) => (e) => setScene({ ...scene, [field]: e.target.type === 'checkbox' ? e.target.checked : e.target.type === 'number' ? Number(e.target.value) : e.target.value });

  useEffect(() => {
    let current = true;
    const timer = setTimeout(async () => {
      try {
        const found = await call('/api/lab/scene', { token, method: 'POST', body: scene });
        if (current) { setRecords(found); setError(''); }
      } catch (e) {
        if (current) setError(e.message);
      }
    }, 250);
    return () => { current = false; clearTimeout(timer); };
  }, [scene, token]);

  return (
    <fieldset>
      <legend>What the bank's records say</legend>
      <p className="truth">{describe(scene)}</p>
      <Notice error={error} />
      <details>
        <summary>Change the records</summary>
        <div className="fields">
          <label className="full">Situation
            <select value={scene.situation} onChange={set('situation')}>
              <option value="PAID_OUT">Money left the customer's account</option>
              <option value="MONEY_FROZEN">The customer's money is frozen</option>
            </select>
          </label>
          <Pick label="Customer's bank" value={scene.bank} onChange={set('bank')} options={CALLER_BANKS} />
          <label>Amount (Tk)<input type="number" min="100" max="1000000" value={scene.amount || ''} onChange={set('amount')} required /></label>
          <Pick label={out ? "Receiver's bank" : "Sender's bank"} value={scene.other_bank} onChange={set('other_bank')} options={BANKS} />
          <label>Payment note<input value={scene.memo} maxLength={80} onChange={set('memo')} placeholder="empty" /></label>
          {out ? (
            <>
              <div className="full"><Pick label="The receiver is" value={scene.other_party} onChange={set('other_party')} options={PARTIES} /></div>
              {scene.other_party !== 'SHOP' && (
              <label className="full">The receiver's normal income in a month (Tk) <span className="optional">0 means a third of the amount</span>
                <input type="number" min="0" max="10000000" value={scene.other_income} onChange={set('other_income')} />
              </label>
            )}
            <label>Then sent on (Tk)<input type="number" min="0" value={scene.moved_on} onChange={set('moved_on')} /></label>
              <Pick label="To a bank" value={scene.moved_bank} onChange={set('moved_bank')} options={BANKS} />
              <label>Cashed out (Tk)<input type="number" min="0" value={scene.cashed_out} onChange={set('cashed_out')} /></label>
            </>
          ) : (
            <>
              <label className="check full"><input type="checkbox" checked={scene.paid_before} onChange={set('paid_before')} /> The same sender paid this amount every month</label>
              <label className="check full"><input type="checkbox" checked={scene.reported_stolen} onChange={set('reported_stolen')} /> Someone reported this payment as stolen</label>
            </>
          )}
        </div>
      </details>
      {records && !error && <RecordList records={records} />}
    </fieldset>
  );
}

/** The truth of the scene in plain words, so the tester can compare it with the message and with the outcome. */
function describe(s) {
  if (s.situation === 'MONEY_FROZEN') {
    return `${taka(s.amount)} from ${BANKS[s.other_bank]} came into the customer's ${BANKS[s.bank]} account and is frozen now. `
      + `${s.paid_before ? 'The same sender paid this amount in each of the last four months.' : 'This sender never paid the customer before.'}`
      + `${s.reported_stolen ? ' Someone reported the payment as stolen.' : ''}`;
  }
  const who = { STRANGER: 'a person they never paid before', KNOWN: 'a person they paid three times before', SHOP: 'a shop they paid three times before' }[s.other_party];
  const then = [s.moved_on > 0 && `${taka(s.moved_on)} went on to ${BANKS[s.moved_bank]}`, s.cashed_out > 0 && `${taka(s.cashed_out)} was cashed out`].filter(Boolean);
  return `12 minutes ago, ${taka(s.amount)} left the customer's ${BANKS[s.bank]} account (TX-7001). It went to ${who}, at ${BANKS[s.other_bank]}`
    + `${s.other_income > 0 && s.other_party !== 'SHOP' ? `, whose normal income is ${taka(s.other_income)} a month` : ''}`
    + `${s.memo ? `, with the note “${s.memo}”` : ''}.${then.length ? ` Then ${then.join(', and ')}.` : ''}`;
}

const Pick = ({ label, value, onChange, options }) => (
  <label>{label}
    <select value={value} onChange={onChange}>{Object.entries(options).map(([id, name]) => <option key={id} value={id}>{name}</option>)}</select>
  </label>
);

function RecordList({ records }) {
  return (
    <details>
      <summary>See all {records.transfers.length} payments on record. You own {records.caller_account}</summary>
      <Table head={['Date', 'Transaction', 'From', 'To', 'Amount', 'Note']}>
        {records.transfers.map((t) => (
          <tr key={t.ref}>
            <td>{t.at.slice(0, 10)} {clock(t.at)}</td><td>{t.ref}</td><td>{t.from_account}</td><td>{t.to_account}</td><td className="num">{taka(t.amount)}</td><td>{t.memo}</td>
          </tr>
        ))}
      </Table>
    </details>
  );
}

const STAGES = [
  ['Understands the message', 'AI', 'Turns Bangla, Banglish or English into facts: what is wanted, how much, which payment. It can only fill in a form. It has no button to press.'],
  ["Checks the bank's records", 'Code', 'Looks the payment up and follows the money from bank to bank. What the customer claims counts for nothing until a record shows it.'],
  ['Weighs the story against the records', 'AI', 'When something speaks against a report, the customer is asked first, and nobody is frozen while it is in doubt. A request to release money is always weighed.'],
  ["Acts within the bank's rule", 'Code', "Finds the document that allows a freeze, collects the proof it asks for, and freezes only the stolen amount."],
  ['Explains the result', 'Code', 'Tells the customer and the bank what was done, why, and what is still unsure.'],
];

function HowItWorks() {
  return (
    <section className="panel">
      <h3>What happens to every message</h3>
      <ol className="stages">
        {STAGES.map(([title, who, about]) => <li className="stage" key={title}><h4>{title} <Actor who={who} /></h4><p>{about}</p></li>)}
      </ol>
      <p className="quiet">Send a message, and this side shows the same five steps with what was found.</p>
    </section>
  );
}

function Earlier() {
  const { data, error } = useLive('/api/lab/tests');
  return (
    <section className="panel">
      <h3>Your earlier tests</h3>
      <Loading data={data} error={error} empty={data && !data.tests.length && 'None yet.'}>
        {data?.tests.map((t) => (
          <a className="case" key={t.id} href={linkTo('test', t.id)}>
            <span><strong>{t.run_id}</strong> {t.intent ? caseType(t.intent) : 'Not read yet'}{t.outcome && `: ${plainWords(t.outcome).toLowerCase()}`}</span>
            <small className="one-line">{t.message}</small>
          </a>
        ))}
      </Loading>
    </section>
  );
}

function Test({ id }) {
  const [finished, setFinished] = useState(false);
  const { data, error, reload } = useLive(`/api/lab/tests/${id}`, finished ? 0 : FOLLOW_MS);
  const top = useRef(null);
  useEffect(() => { if (data?.state === 'DONE') setFinished(true); }, [data]);
  useEffect(() => { if (window.innerWidth <= 900) top.current?.scrollIntoView(); }, []);
  return (
    <section className="panel" ref={top} aria-live="polite">
      <Loading data={data} error={error}>{data && <Live test={data} reload={reload} />}</Loading>
    </section>
  );
}

function Live({ test, reload }) {
  const { record, understood, state } = test;
  const done = state === 'DONE';
  const answers = (record?.steps || []).filter((s) => s.step_type === 'RESULT_ASK_CALLER');
  const asked = (record?.steps || []).filter((s) => s.step_type === 'ACTION_ASK_CALLER');
  const last = record ? record.case.message_to_caller : test.reply;
  return (
    <>
      <header className="test-head">
        <h3>Test {test.run_id}</h3>
        <span className={`state ${state.toLowerCase()}`}>{{ WORKING: 'Working', WAITING: 'Waiting for your answer', DONE: 'Finished' }[state]}</span>
        <span className="quiet">{test.cost.calls} AI call{test.cost.calls === 1 ? '' : 's'}, {usd(test.cost.usd)}</span>
        <a href={linkTo('test')}>Earlier tests</a>
      </header>

      <div className="chat">
        <div className="bubble mine"><Marked text={test.message} u={understood} /></div>
        {asked.map((s, i) => (
          <React.Fragment key={s.id}>
            <div className="bubble">{QUESTIONS[s.summary.split(' on ')[1]] || stepInfo(s)}</div>
            {answers[i] && <div className="bubble mine">{answers[i].result.status === 'AVAILABLE' ? answers[i].result.text || 'Sent a file' : 'I don’t have that'}</div>}
          </React.Fragment>
        ))}
        {test.question && <Answer key={`${test.question}${answers.length}`} id={test.id} reload={reload} />}
        {done && last && <div className="bubble">{withTaka(last)}</div>}
        {state === 'WORKING' && <p className="working">Working on it…</p>}
      </div>

      <h3>What happened inside</h3>
      <Handling understood={understood} record={record} reply={test.reply} done={done} />
      {record?.ledger.length > 0 && (
        <>
          <h3>Where the money went</h3>
          <MoneyMap ledger={record.ledger} freezes={record.freezes} honest={record.honest_accounts} />
        </>
      )}
      {record && done && <p><a href={linkTo('cases', record.case.run_uid, record.case.case_id)}>Open the full case, with every step and its proof</a></p>}
    </>
  );
}

const stepInfo = (s) => plainWords(s.summary.split(' on ')[1] || s.summary);

/** The customer's words, with the parts that the AI used marked. */
function Marked({ text, u }) {
  const parts = [...(u?.key_phrases || []), u?.transfer_ref, u?.reported_account_id].filter((p) => typeof p === 'string' && p.length > 2 && text.includes(p));
  if (!parts.length) return text;
  const escaped = [...new Set(parts)].sort((a, b) => b.length - a.length).map((p) => p.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
  return text.split(new RegExp(`(${escaped.join('|')})`)).map((piece, i) => (i % 2 ? <mark key={i}>{piece}</mark> : piece));
}

function Answer({ id, reload }) {
  const { token } = useSession();
  const [text, setText] = useState('');
  const [files, setFiles] = useState([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const send = async (body) => {
    setBusy(true);
    try {
      await call(`/api/lab/tests/${id}/answer`, { token, method: 'POST', body });
      reload();
    } catch (e) {
      setError(e.message);
      setBusy(false);
    }
  };
  const submit = async (e) => {
    e.preventDefault();
    try {
      await send({ text, files: await Promise.all(files.map(readPdf)) });
    } catch (err) {
      setError(err.message);
    }
  };
  return (
    <form className="answer-box" onSubmit={submit}>
      <label>Your answer as the customer<textarea rows={2} autoFocus value={text} maxLength={3000} onChange={(e) => setText(e.target.value)} /></label>
      <label>PDF <span className="optional">optional</span><input type="file" accept="application/pdf" onChange={(e) => setFiles([...e.target.files])} /></label>
      <Notice error={error} />
      <button className="primary" disabled={busy || (!text.trim() && !files.length)}>Answer</button>{' '}
      <button type="button" disabled={busy} onClick={() => send({})}>I don't have that</button>
    </form>
  );
}
