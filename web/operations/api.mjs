export class Failure extends Error {
  constructor(status, code, id) {
    super(code);
    this.status = status;
    this.id = id;
  }
}

async function request(url, headers, body, signal) {
  const options = {headers, redirect:"error", cache:"no-store", signal:AbortSignal.any([AbortSignal.timeout(30000),...(signal?[signal]:[])])};
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    options.method = "POST";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(url, options);
  if (!response.ok) {
    const {error} = await response.json().catch(() => ({}));
    throw new Failure(response.status, error?.code || "UNAVAILABLE", error?.request_id);
  }
  return response.json();
}

export const validCode = code => /^[!-~]{8,64}$/.test(code);
export const login = code => request("/session", {}, {code});

export async function pages(get, path, filters = {}) {
  const query = new URLSearchParams({limit:200});
  for (const [name,value] of Object.entries(filters)) if (value !== "") query.set(name,value);
  const result = [], seen = new Set();
  for (;;) {
    const {items, next_cursor:cursor} = await get(path + "?" + query);
    if (!Array.isArray(items) || (cursor!==null && (!items.length || typeof cursor!=="string")))
      throw Error("INCOMPLETE_PAGE");
    result.push(...items);
    if (cursor === null) return result;
    if (!cursor || seen.has(cursor)) throw new Error("INVALID_CURSOR");
    seen.add(cursor);
    query.set("after",cursor);
  }
}

// Keep the original body and key through a reload. Never persist the bearer.
export function posting(send, storage, slot) {
  let pending = JSON.parse(storage.getItem(slot) || "null");
  let busy = false;
  function clear() {
    storage.removeItem(slot);
    pending = null;
  }
  async function attempt(first) {
    if (busy || !pending) throw new Error("BUSY");
    busy = true;
    try {
      const result = await send(pending);
      clear();
      return result;
    } catch (error) {
      // Revoked access and key conflicts do not prove the original write failed.
      if (error instanceof Failure && (first || (error.status===409 && error.message!=="IDEMPOTENCY_CONFLICT")) &&
          [400,403,404,409,413,422].includes(error.status)) clear();
      throw error;
    } finally {
      busy = false;
    }
  }
  return {
    get pending() { return pending; },
    get busy() { return busy; },
    async submit({path, body}) {
      if (pending || busy) throw new Error("BUSY");
      const operation = {path, body:structuredClone(body), key:crypto.randomUUID()};
      storage.setItem(slot,JSON.stringify(operation));
      pending = operation;
      return attempt(true);
    },
    retry:()=>attempt(false)
  };
}

export function journalSlot({run,business,actor,warehouses}) {
  return "distri."+JSON.stringify([run,business,actor,[...warehouses].sort()]);
}

export function connect(session) {
  const {token,business} = session;
  const prefix = "/api/v1/businesses/" + business;
  // A hosted workspace has no token here. Its server-side session authorizes requests,
  // and the run lets the server refuse a tab whose workspace has been replaced.
  const auth = token ? {Authorization:"Bearer " + token} : {"X-Workspace":session.run};
  const catalogue = new Map();
  function reader(signal) {
    const get = path => request(prefix + path, auth, undefined, signal);
    async function all(path, filters) {
      signal.throwIfAborted();
      const fixed = !filters && (["/skus","/warehouses","/suppliers"].includes(path) || path.endsWith("/packaging"));
      if (fixed && catalogue.has(path)) return catalogue.get(path);
      const rows = await pages(get,path,filters);
      if (fixed) catalogue.set(path,rows);
      return rows;
    }
    return {get,all};
  }
  const send = ({path,body,key}) => request(prefix + path, {...auth, "Idempotency-Key":key},body);
  return {reader,
    writer:posting(send, sessionStorage, journalSlot(session))};
}
