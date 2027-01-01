import React, { useCallback, useMemo, useState } from 'react';
import AdminPage from './AdminPage';
import AnswersPage from './AnswersPage';
import CasesPage from './CasesPage';
import DocumentsPage from './DocumentsPage';
import FreezesPage from './FreezesPage';
import { linkTo, Session, useRoute } from './hooks';
import LabPage from './LabPage';
import Login from './Login';
import NoticesPage from './NoticesPage';

const STORED = 'golden-hour-session';
const PAGES = {
  overview: ['Overview', AdminPage],
  test: ['Test the AI', LabPage],
  cases: ['Cases', CasesPage],
  freezes: ['Freezes', FreezesPage],
  answers: ['Questions', AnswersPage],
  notices: ['Notices', NoticesPage],
  documents: ['Documents', DocumentsPage],
};

const readStored = () => {
  try {
    return JSON.parse(localStorage.getItem(STORED));
  } catch {
    return null;
  }
};

export default function App() {
  const [login, setLogin] = useState(readStored);
  const [reason, setReason] = useState('');
  const [page, ...params] = useRoute();

  const signIn = (session) => {
    localStorage.setItem(STORED, JSON.stringify(session));
    setReason('');
    setLogin(session);
  };
  const signOut = useCallback((why = '') => {
    localStorage.removeItem(STORED);
    setReason(why);
    setLogin(null);
  }, []);
  const session = useMemo(() => login && { ...login, onDenied: signOut }, [login, signOut]);

  if (!session?.user) return <Login onLogin={signIn} reason={reason} />;

  const admin = session.user.role === 'ADMIN';
  const allowed = Object.keys(PAGES).filter((key) => admin || key !== 'overview');
  const current = allowed.includes(page) ? page : allowed[0];
  const Page = PAGES[current][1];
  const pageProps = { cases: { runUid: params[0], caseId: params[1] }, documents: { docId: params[0] }, test: { testId: params[0] } }[current] || {};

  return (
    <Session.Provider value={session}>
      <header className="top">
        <strong className="brand">Golden Hour</strong>
        <nav>{allowed.map((key) => <a key={key} href={linkTo(key)} aria-current={key === current ? 'page' : undefined}>{PAGES[key][0]}</a>)}</nav>
        <span className="who">{session.user.username}, {admin ? 'admin' : session.user.bank}</span>
        <button onClick={() => signOut()}>Sign out</button>
      </header>
      <main><Page {...pageProps} /></main>
    </Session.Provider>
  );
}
