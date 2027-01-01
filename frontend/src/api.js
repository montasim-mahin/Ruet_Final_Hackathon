export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

const describe = (detail) => (Array.isArray(detail) ? detail.map((d) => `${d.loc?.at(-1)}: ${d.msg}`).join('. ') : detail);

async function request(path, { token, method = 'GET', body } = {}) {
  const headers = {};
  if (body) headers['Content-Type'] = 'application/json';
  if (token) headers.Authorization = `Bearer ${token}`;
  let res;
  try {
    res = await fetch(path, { method, headers, body: body && JSON.stringify(body) });
  } catch {
    throw new ApiError(0, "Can't reach the server. Check the connection; the page keeps trying.");
  }
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    throw new ApiError(res.status, describe(data.detail) || `The server answered ${res.status}.`);
  }
  return res;
}

export const call = async (path, options) => (await request(path, options)).json();
export const download = async (path, token) => (await request(path, { token })).blob();
export const casePath = (c) => `/api/portal/cases/${encodeURIComponent(c.run_uid)}/${c.case_id}`;
