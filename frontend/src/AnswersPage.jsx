import React from 'react';
import { clock, plainWords } from './format';
import { useLive } from './hooks';
import { Loading } from './ui';

export default function AnswersPage() {
  const { data, error } = useLive('/api/portal/answers');
  return (
    <section className="panel">
      <h2>Questions answered</h2>
      <p className="quiet">Messages that needed no case. Answers use your notices and your bank's published announcements.</p>
      <Loading data={data} error={error} empty={data && !data.answers.length && 'No questions yet.'}>
        {data?.answers.map((m) => (
          <article className="answer" key={`${m.run_id}${m.message_id}`}>
            <small>Run {m.run_id}, {clock(m.at)}, {m.bank}, {plainWords(m.intent)}</small>
            <p>{m.text_summary}</p>
            <p className="reply">{m.reply_text}</p>
          </article>
        ))}
      </Loading>
    </section>
  );
}
