import React, { useState } from 'react';
import { download } from './api';
import { linkTo, useLive, useSession } from './hooks';
import Markdown from './Markdown';
import { Loading, Notice, Tag } from './ui';

export default function DocumentsPage({ docId }) {
  const { data, error } = useLive('/api/portal/documents');
  const [search, setSearch] = useState('');
  const shown = (data?.documents || []).filter((d) => `${d.doc_id} ${d.title}`.toLowerCase().includes(search.toLowerCase()));
  return (
    <div className={`split ${docId ? 'has-detail' : ''}`}>
      <aside className="panel list">
        <label>Find a document<input type="search" value={search} onChange={(e) => setSearch(e.target.value)} /></label>
        <Loading data={data} error={error} empty={!shown.length && (search ? 'No document matches.' : 'The library loads when the first run starts.')}>
          {shown.map((d) => (
            <a className="case" key={d.doc_id} href={linkTo('documents', d.doc_id)} aria-current={d.doc_id === docId || undefined}>
              <span><strong>{d.doc_id}</strong> {d.title}</span>
              <small>{d.issuer}, in force from {d.effective} {d.withdrawn ? <Tag tone="bad">Withdrawn</Tag> : null}</small>
            </a>
          ))}
        </Loading>
      </aside>
      <div className="panel">{docId ? <Document key={docId} docId={docId} /> : <p className="quiet">Choose a document to read it. Only the bank can change its documents.</p>}</div>
    </div>
  );
}

function Document({ docId }) {
  const { token } = useSession();
  const { data: d, error } = useLive(`/api/portal/documents/${docId}`);
  const [pdf, setPdf] = useState('');
  const [problem, setProblem] = useState('');
  const open = async () => {
    try {
      setPdf(URL.createObjectURL(await download(`/api/portal/documents/${docId}/file`, token)));
      setProblem('');
    } catch (e) {
      setProblem(e.message);
    }
  };
  return (
    <Loading data={d} error={error}>
      {d && (
        <article className="detail">
          <a className="back" href={linkTo('documents')}>All documents</a>
          <h2>{d.title}</h2>
          <p className="quiet">{d.doc_id}, {d.issuer}, in force from {d.effective}{d.replaces && `, replaces ${d.replaces}`}</p>
          {d.body && <Markdown text={d.body} />}
          {!!d.is_pdf && !pdf && <button className="primary" onClick={open}>Show the PDF</button>}
          <Notice error={problem} />
          {pdf && <iframe title={d.title} src={pdf} />}
        </article>
      )}
    </Loading>
  );
}
