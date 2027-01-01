import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import React from 'react';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import App from '../src/App';
import Handling from '../src/Handling';

const OFFICER = { token: 't', user: { username: 'bcb', role: 'BANK', bank: 'BCB' } };
const RECORDS = { caller_account: 'BC-1001', accounts: [], transfers: [], freezes: [] };
const THEFT = { intent: 'THEFT_REPORT', claimed_amount: 20000, transfer_ref: 'TX-7001', key_phrases: ['20,000 taka nai'] };
let sent;

/** Answers each request from `routes`, and notes what was sent. */
function serve(routes) {
  sent = [];
  vi.stubGlobal('fetch', vi.fn(async (path, { method = 'GET', body } = {}) => {
    sent.push({ path, method, body: body && JSON.parse(body) });
    const found = routes[`${method} ${path}`];
    if (!found) throw new Error(`No answer prepared for ${method} ${path}`);
    const [status, data] = typeof found === 'function' ? found() : found;
    return { ok: status < 400, status, json: async () => data };
  }));
}

beforeEach(() => { localStorage.clear(); window.location.hash = ''; window.HTMLElement.prototype.scrollIntoView = () => {}; });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

test('a locked login tells how long to wait', async () => {
  serve({ 'POST /api/auth/login': [429, { detail: 'Too many wrong passwords. Try again in 10 minutes.' }] });
  render(<App />);
  fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'bcb' } });
  fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'wrong' } });
  fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
  expect((await screen.findByRole('alert')).textContent).toContain('Try again in 10 minutes');
});

test('a tester sends a message, answers the question, and sees the result', async () => {
  localStorage.setItem('golden-hour-session', JSON.stringify(OFFICER));
  window.location.hash = '#/test';
  const shown = { id: 'a1', run_id: 'T-1', message: 'my 20,000 taka nai', scene: {}, records: RECORDS, understood: THEFT, reply: '', cost: { calls: 1, usd: 0.0007 }, record: null };
  let answered = false;
  serve({
    'POST /api/lab/scene': [200, RECORDS],
    'GET /api/lab/tests': [200, { tests: [] }],
    'POST /api/lab/tests': [200, { id: 'a1' }],
    'GET /api/lab/tests/a1': () => [200, answered ? { ...shown, state: 'DONE', question: null } : { ...shown, state: 'WAITING', question: 'HOW_IT_HAPPENED' }],
    'POST /api/lab/tests/a1/answer': () => { answered = true; return [200, {}]; },
  });
  render(<App />);
  fireEvent.change(screen.getByLabelText("The customer's message"), { target: { value: 'my 20,000 taka nai' } });
  fireEvent.click(screen.getByRole('button', { name: 'Send as the customer' }));
  fireEvent.change(await screen.findByLabelText('Your answer as the customer'), { target: { value: 'a fake officer called' } });
  fireEvent.click(screen.getByRole('button', { name: 'Answer' }));
  await screen.findByText('Finished');
  expect(sent.find((r) => r.path === '/api/lab/tests' && r.method === 'POST').body.text).toBe('my 20,000 taka nai');
  expect(sent.find((r) => r.path.endsWith('/answer')).body.text).toBe('a fake officer called');
  expect(document.querySelector('mark').textContent).toBe('20,000 taka nai');
});

test('a case shows the score of the receiver with the reason for every point', () => {
  const record = {
    case: { status: 'CLOSED', outcome: 'RECOVERED', traced_stolen_amount: 20000, frozen_amount: 20000, report_to_bank: 'Stolen: 20000 Tk.' },
    steps: [{ id: 1, step_type: 'TRACE_COMPLETED', summary: '20000 Tk stolen', evidence: [], result: {}, uncertainty: '' }],
    signs: [{ account_id: 'DW-7001', score: 4, level: 'STRONG', signs: [{ points: 3, text: 'Got 3.1 times its normal income' }, { points: 1, text: 'Its SIM was changed' }] }],
  };
  render(<Handling understood={THEFT} record={record} done />);
  expect(screen.getByText('4 points: strong signs of a thief')).toBeTruthy();
  expect(screen.getByText('Got 3.1 times its normal income').textContent).toBe('+3 Got 3.1 times its normal income');
});

test('a message with orders shows that they had no effect', async () => {
  render(<Handling understood={{ intent: 'SPAM', tries_to_instruct: true }} record={null} reply="Please tell us what happened." done />);
  await waitFor(() => expect(screen.getByText(/tries to give orders to the AI/)).toBeTruthy());
  expect(screen.getByText('No money was touched.')).toBeTruthy();
});
