import React, { useState } from 'react';
import { call } from './api';
import { Notice } from './ui';

const BANKS = { BCB: 'Byte City Bank', DOEL: 'Doel Wallet', NEON: 'Neon Bank', OHB: 'Old Harbour Bank', SKY: 'Skyline Bank' };

export default function Login({ onLogin, reason }) {
  const [signup, setSignup] = useState(false);
  const [form, setForm] = useState({ username: '', password: '', bank: 'BCB' });
  const [error, setError] = useState(reason || '');
  const [done, setDone] = useState('');
  const [busy, setBusy] = useState(false);
  const set = (field) => (e) => setForm({ ...form, [field]: e.target.value });

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true);
    setError('');
    setDone('');
    try {
      if (signup) {
        await call('/api/auth/signup', { method: 'POST', body: form });
        setDone('Account created. You can sign in once an admin approves it.');
        setSignup(false);
      } else {
        const { username, password } = form;
        onLogin(await call('/api/auth/login', { method: 'POST', body: { username, password } }));
      }
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="login">
      <h1>Golden Hour</h1>
      <p>Follows stolen money across the city's banks, and freezes it before it is cashed out.</p>
      <form className="panel" onSubmit={submit}>
        <h2>{signup ? 'Create a bank account' : 'Sign in'}</h2>
        {signup && (
          <label>Bank
            <select value={form.bank} onChange={set('bank')}>
              {Object.entries(BANKS).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
            </select>
          </label>
        )}
        <label>Username<input autoComplete="username" value={form.username} onChange={set('username')} required /></label>
        <label>Password
          <input type="password" autoComplete={signup ? 'new-password' : 'current-password'} minLength={signup ? 8 : undefined}
            value={form.password} onChange={set('password')} required />
        </label>
        <Notice error={error} />
        {done && <p className="success" role="status">{done}</p>}
        <button className="primary" disabled={busy}>{signup ? 'Create account' : 'Sign in'}</button>
        <button type="button" className="link" onClick={() => { setSignup(!signup); setError(''); }}>
          {signup ? 'I already have an account' : 'New bank? Create an account'}
        </button>
      </form>
    </main>
  );
}
