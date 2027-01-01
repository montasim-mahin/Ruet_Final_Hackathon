import React from 'react';

export const Tag = ({ tone = 'plain', children }) => <span className={`tag ${tone}`}>{children}</span>;

export const Actor = ({ who }) => <span className={`actor ${who.toLowerCase()}`}>{who}</span>;

export const Notice = ({ error }) => (error ? <p className="alert" role="alert">{error}</p> : null);

export function Loading({ data, error, empty, children }) {
  if (!data) return error ? <Notice error={error} /> : <p className="quiet">Loading…</p>;
  return (
    <>
      <Notice error={error} />
      {empty ? <p className="quiet">{empty}</p> : children}
    </>
  );
}

export const Table = ({ head, children }) => (
  <div className="scroll">
    <table>
      <thead><tr>{head.map((h) => <th key={h}>{h}</th>)}</tr></thead>
      <tbody>{children}</tbody>
    </table>
  </div>
);
