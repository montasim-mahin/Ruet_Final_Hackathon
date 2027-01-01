import React from 'react';
import { clock, freezeState, taka } from './format';
import { linkTo, useLive, useSession } from './hooks';
import { Loading, Table, Tag } from './ui';

export default function FreezesPage() {
  const { user } = useSession();
  const { data, error } = useLive('/api/portal/freezes');
  return (
    <section className="panel">
      <h2>{user.bank ? `Freezes on ${user.bank} accounts` : 'Freezes at every bank'}</h2>
      <Loading data={data} error={error} empty={data && !data.freezes.length && 'Nothing has been frozen here yet.'}>
        <Table head={['Run', 'Time', 'Account', 'Amount', 'Kind', 'State', 'Allowed by', 'Case']}>
          {data?.freezes.map((f) => {
            const [label, tone] = freezeState(f.status);
            return (
              <tr key={`${f.run_uid}${f.freeze_id}`}>
                <td>{f.run_id}</td><td>{clock(f.created_at)}</td><td>{f.account_id}</td><td className="num">{taka(f.amount)}</td>
                <td>{f.kind === 'TEMPORARY' ? 'Temporary' : 'Permanent'}</td><td><Tag tone={tone}>{label}</Tag></td>
                <td>{f.basis_doc && <a href={linkTo('documents', f.basis_doc)}>{f.basis_doc}</a>}</td>
                <td><a href={linkTo('cases', f.run_uid, f.case_id)}>{f.case_id}</a></td>
              </tr>
            );
          })}
        </Table>
      </Loading>
    </section>
  );
}
