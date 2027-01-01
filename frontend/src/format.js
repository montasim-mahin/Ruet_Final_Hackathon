export const taka = (n) => `${Number(n || 0).toLocaleString('en-IN')} Tk`;
/** Puts separators into the amounts of a text that the engine wrote, such as "20000 Tk". */
export const withTaka = (text) => (text || '').replace(/\b(\d{4,}) Tk/g, (_, n) => taka(n));
export const usd = (n) => `$${Number(n || 0).toFixed(4)}`;
export const clock = (at) => (at || '').slice(11, 16);

const words = (code) => {
  const text = (code || '').replace(/_/g, ' ').toLowerCase();
  return text.charAt(0).toUpperCase() + text.slice(1);
};

const STEPS = {
  CASE_OPENED: 'Case opened',
  MERGED_CALLER: 'Another caller, same theft',
  TRANSFER_MATCHED: 'Found the payment in the records',
  TRACE_COMPLETED: 'Traced the money',
  REPORT_IN_DOUBT: 'Report in doubt',
  JUDGED_BY_RECORDS: 'Decided from the records alone',
  RELEASE_BY_RECORDS: 'Release decided from the records alone',
  REPORT_JUDGED: 'Report weighed against the records',
  LEFT_UNFROZEN: 'Left an honest account alone',
  RELEASE_DECISION: 'Release decided',
  CALLER_UPDATE: 'The caller wrote again',
  PDF_ANALYZED: 'Read a file',
  CORRECTION_USED: "Used an officer's correction",
  RULE_CHANGE: 'The bank changed its rule',
  RULE_LEARNED: "Learned from the bank's refusal",
  FREEZE_LAPSED: 'A temporary freeze ended',
  CASE_CLOSED: 'Case closed',
  RUN_ENDED: 'The run ended',
  ACTION_REQUEST_FREEZE: 'Asked the bank to freeze',
  RESULT_REQUEST_FREEZE: 'The bank answered the freeze request',
  ACTION_CONFIRM_FREEZE: 'Asked to confirm a freeze',
  RESULT_CONFIRM_FREEZE: 'The bank answered the confirmation',
  ACTION_RELEASE_FREEZE: 'Asked to release money',
  RESULT_RELEASE_FREEZE: 'The bank answered the release',
  ACTION_ASK_CALLER: 'Asked the caller',
  RESULT_ASK_CALLER: 'The caller answered',
  ACTION_WATCH_ACCOUNT: 'Started watching an account',
  RESULT_WATCH_ACCOUNT: 'Watch confirmed',
  ACTION_ESCALATE: 'Asked for approval',
  RESULT_ESCALATE: 'Approval answered',
};
export const stepName = (type) => STEPS[type] || words(type);

/** Turns the engine's short records, such as "Sent REQUEST_FREEZE on DW-1 for 500 Tk", into a sentence. */
export function stepText(step) {
  const sent = step.summary.match(/^Sent [A-Z_]+(?: on ([\w-]+))?(?: for (\d+) Tk)?$/);
  if (sent) return [sent[1] && (/^[A-Z]{2}-/.test(sent[1]) ? sent[1] : words(sent[1])), sent[2] && taka(sent[2])].filter(Boolean).join(', ');
  const answer = step.summary.match(/^[A-Z_]+: ([A-Z_]+)(?: \(([A-Z_]+)\))?$/);
  if (answer) return answer[2] ? `${words(answer[1])}: ${words(answer[2]).toLowerCase()}` : words(answer[1]);
  return withTaka(step.summary.replace(/^[A-Z]+(?:_[A-Z]+)*: /, ''));
}

/** Who did a step. The same four colours are used everywhere. */
const AI_STEPS = ['CASE_OPENED', 'PDF_ANALYZED', 'REPORT_JUDGED', 'RELEASE_DECISION', 'CORRECTION_USED'];
export function actorOf(type) {
  if (AI_STEPS.includes(type)) return 'AI';
  if (type === 'CALLER_UPDATE' || type === 'RESULT_ASK_CALLER') return 'Customer';
  return type.startsWith('RESULT_') || type === 'RULE_CHANGE' || type === 'FREEZE_LAPSED' ? 'Bank' : 'Code';
}

const TYPES = {
  THEFT_REPORT: 'Theft report',
  RELEASE_REQUEST: 'Release request',
  QUARREL_NOT_THEFT: 'Quarrel, not theft',
  GENERAL_QUESTION: 'Question, no case needed',
  SPAM: 'Spam or orders, no case needed',
};
export const caseType = (type) => TYPES[type] || words(type);

const OUTCOMES = {
  RECOVERED: ['Recovered', 'good'],
  RELEASED: ['Released', 'good'],
  PARTIAL: ['Partly recovered', 'warn'],
  LOST: ['Lost', 'bad'],
  REJECTED: ['Rejected', 'plain'],
  RELEASE_REFUSED: ['Release refused', 'plain'],
};

/** [label, tone] for a case, with the most pressing fact first. */
export function caseState(c) {
  if (c.status !== 'OPEN') return OUTCOMES[c.outcome] || [words(c.outcome || c.status), 'plain'];
  if (c.run_status === 'ENDED') return ['Not closed in time', 'bad'];
  if (c.urgent) return ['Urgent: money not frozen', 'bad'];
  return ['In progress', 'info'];
}

export const isUnsure = (c) => c.confidence_label === 'UNSURE';

const FREEZES = {
  ACTIVE: ['Active', 'good'],
  UNDER_REVIEW: ['Under review', 'warn'],
  LAPSED: ['Lapsed', 'bad'],
  RELEASED: ['Released', 'plain'],
  RENEWED: ['Renewed', 'plain'],
};
export const freezeState = (status) => FREEZES[status] || [words(status), 'plain'];
export const plainWords = words;
