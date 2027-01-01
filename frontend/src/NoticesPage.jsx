import React, { useState } from 'react';
import { call } from './api';
import { useLive, useSession } from './hooks';
import { Loading, Notice } from './ui';

const EMPTY = { id: null, title: '', content: '' };

export default function NoticesPage() {
  const { token, user } = useSession();
  const { data, error, reload } = useLive('/api/portal/notices');
  const [draft, setDraft] = useState(EMPTY);
  const [problem, setProblem] = useState('');

  const send = async (path, options) => {
    try {
      await call(path, { token, ...options });
      setDraft(EMPTY);
      setProblem('');
      reload();
    } catch (e) {
      setProblem(e.message);
    }
  };
  const save = (e) => {
    e.preventDefault();
    const body = { title: draft.title, content: draft.content };
    send(draft.id ? `/api/portal/notices/${draft.id}` : '/api/portal/notices', { method: draft.id ? 'PUT' : 'POST', body });
  };

  return (
    <section className="panel narrow">
      <h2>Notices</h2>
      <p className="quiet">
        The AI uses these in its very next answer{user.bank ? ` to a ${user.bank} customer` : ', at every bank'}. A notice can answer a question, but never allow a freeze.
      </p>
      <form onSubmit={save}>
        <label>Title<input value={draft.title} maxLength={200} onChange={(e) => setDraft({ ...draft, title: e.target.value })} required /></label>
        <label>Notice
          <textarea rows={3} value={draft.content} maxLength={4000} placeholder="On Thursday our branches close at 2 PM."
            onChange={(e) => setDraft({ ...draft, content: e.target.value })} required />
        </label>
        <Notice error={problem} />
        <button className="primary">{draft.id ? 'Save changes' : 'Add notice'}</button>
        {draft.id && <button type="button" className="link" onClick={() => setDraft(EMPTY)}>Cancel</button>}
      </form>
      <Loading data={data} error={error} empty={data && !data.notices.length && 'No notices yet.'}>
        {data?.notices.map((n) => (
          <article className="answer" key={n.id}>
            <h3>{n.title} {!user.bank && <small>{n.bank}</small>}</h3>
            <p>{n.content}</p>
            <button onClick={() => setDraft({ id: n.id, title: n.title, content: n.content })}>Edit</button>{' '}
            <button className="danger" onClick={() => window.confirm(`Remove "${n.title}"?`) && send(`/api/portal/notices/${n.id}`, { method: 'DELETE' })}>Remove</button>
          </article>
        ))}
      </Loading>
    </section>
  );
}
