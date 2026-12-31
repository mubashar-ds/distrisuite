// Sessions live in an HTTP-only cookie. Pages only see the state of the workspace.
const sample = "The INV-104 sample report needs no workspace.";

export function startMessage(code, seconds) {
  const wait = seconds>90 ? "about "+Math.ceil(seconds/60)+" minutes" : "a minute";
  return ({
    CAPACITY_REACHED:"All demonstration workspaces are in use right now. Please try again in "+wait+". "+sample,
    TOO_MANY_STARTS:"Several workspaces were started from this network recently. Please try again in "+wait+". "+sample
  })[code] || "The workspace could not be started. Please try again in a moment. "+sample;
}

export function endedMessage(reason) {
  return ({
    idle:"Your workspace closed after a period without activity.",
    expired:"Your workspace reached its one-hour limit.",
    closed:"Your workspace has been closed.",
    failed:"We could not prepare your workspace.",
    replaced:"This workspace was replaced by a newer one.",
    lost:"Your earlier workspace has closed. This happens after a period without activity or when the demonstration service restarts."
  })[reason] || "Your workspace was interrupted and could not be kept.";
}

// The session cookie outlives its workspace, and a rested service forgets how each one ended.
// This reminder names the unfinished visit and its latest closing time. Without one, a page
// has nothing to explain. Showing the explanation, or closing normally, removes it.
const NOTE = "distri.open";
export function recall() {
  try {
    const noted = JSON.parse(localStorage.getItem(NOTE));
    return typeof noted?.run==="string" && Number.isFinite(noted.until) ? noted : null;
  } catch { return null; } // Storage can be blocked. The visitor then sees no reminder.
}
export function remember({run, expires}) {
  try { localStorage.setItem(NOTE,JSON.stringify({run,until:expires || Math.ceil(Date.now()/1000)+3600})); } catch { /* As above. */ }
}
// Naming the workspace keeps an old tab from clearing the reminder of a newer one.
export function forget(run) {
  try { if (recall()?.run===run) localStorage.removeItem(NOTE); } catch { /* As above. */ }
}
export function ending(session, noted) {
  if (session?.state!=="ended" || session.reason==="closed" || !noted) return null;
  return session.reason!=="lost" || noted.until*1000>Date.now() ? session.reason : null;
}

export class Refusal extends Error {
  constructor(code, seconds) {
    super(code);
    this.seconds = seconds;
  }
}

async function call(url, body) {
  const options = {cache:"no-store", redirect:"error", signal:AbortSignal.timeout(30000)};
  if (body) Object.assign(options,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
  const response = await fetch(url,options);
  const data = await response.json().catch(()=>({}));
  if (!response.ok) throw new Refusal(data.error?.code || "UNAVAILABLE",Number(response.headers.get("Retry-After")) || 0);
  return data;
}

export const status = () => call("/visitor/session");
// Both name the workspace this page knows. The server refuses if another tab has opened a newer one.
export const start = (mode, replace) => call("/visitor/session",{mode,replace});
export const end = run => call("/visitor/end",{workspace:run});
export const live = session => ["preparing","ready"].includes(session?.state);

// Only the server can confirm a closure. A lost reply says nothing about the outcome, so ask.
export async function close(run) {
  try {
    await end(run);
    return "closed";
  } catch (error) {
    if (error.message==="WORKSPACE_CHANGED") return "replaced";
    const session = await status().catch(()=>null);
    if (live(session) && session.run!==run) return "replaced";
    return session?.state==="ended" ? "closed" : "unknown";
  }
}
