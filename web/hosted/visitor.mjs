// Sessions live in an HTTP-only cookie. Pages only see the state of the workspace.
const sample = "The INV-104 sample report is always available.";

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
    replaced:"This workspace was replaced by a newer one."
  })[reason] || "Your earlier session was not found. The demonstration service may have restarted.";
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
