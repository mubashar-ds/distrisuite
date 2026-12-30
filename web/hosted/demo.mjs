import { workspace } from "./app.mjs";
import { el, div, button, note, panel, strong } from "./ui.mjs";
import { views } from "./state.mjs";
import { number, money } from "./format.mjs";
import { journalSlot } from "./api.mjs";
import { status, start, end, live, startMessage, endedMessage } from "./visitor.mjs";
import { steps, position, facts } from "./tour.mjs";

const root = document.querySelector("#app");
const reminder = document.querySelector("#reminder");
const dialog = document.querySelector("#review");
const BEAT = 60000, WARN = 150;
const gone = "This workspace is no longer available";
let open, beat, current;

function gate(...content) {
  clearInterval(beat);
  reminder.hidden = true;
  // A review left open would cover this page.
  dialog.oncancel = null;
  dialog.close();
  root.replaceChildren(div("login",div("gate",div("brand",el("img",{src:"/mark.svg",alt:""}),"DistriSuite"),
    el("section",{className:"panel"},content),note("Fictional data · Private to this browser"))));
}
const home = () => el("a",{href:"/"},"Back to the start page");
const report = () => el("a",{href:"/example"},"View the INV-104 sample report");

function choose(heading, text) {
  document.title = heading+" · DistriSuite";
  const alert = el("p",{role:"alert"},text);
  const options = [["Try Interactive Demo","interactive","primary"],["Start Guided Walkthrough","guided","secondary"]]
    .map(([label,mode,style])=>button(label,()=>begin(mode),style));
  async function begin(mode) {
    for (const option of options) option.disabled = true;
    try {
      await start(mode);
      prepare();
    } catch (error) {
      if (error.message==="WORKSPACE_ACTIVE") return prepare();
      alert.textContent = startMessage(error.message,error.seconds);
      for (const option of options) option.disabled = false;
    }
  }
  gate(el("h1",{},heading),alert,...options,report(),home());
}

function replaced() {
  document.title = gone+" · DistriSuite";
  gate(el("h1",{},gone),el("p",{role:"alert"},"Another tab has opened a newer workspace. Nothing in it was changed from here."),
    button("Open the current workspace",prepare,"primary"),home());
}

async function leave(expired, left) {
  open = null;
  clearInterval(beat);
  let session;
  if (!expired) {
    const refused = await end(left.run).then(()=>null,error=>error.message);
    if (refused!=="WORKSPACE_CHANGED") return location.assign("/");
  } else session = await status().catch(()=>null);
  // Only this workspace's unconfirmed entry. A newer workspace keeps its own.
  sessionStorage.removeItem(journalSlot(left));
  if (!expired || (live(session) && session.run!==left.run)) return replaced();
  const reason = session ? session.reason : "expired";
  choose(gone,endedMessage(reason)+" You can start a fresh demonstration.");
}

function guide(api, view, go) {
  const box = el("section",{className:"tour","aria-label":"Guided walkthrough"},note("Checking your progress…"));
  const bar = at => div("steps",steps.map((_,i)=>el("span",{className:i<at?"done":i===at?"now":""})));
  (async()=>{
    const at = position(await facts(api));
    if (at<steps.length) {
      const step = steps[at];
      box.replaceChildren(bar(at),el("small",{className:"count"},"Step "+(at+1)+" of "+steps.length),el("h2",{},step.title),
        note(step.why),view===step.view ? el("p",{className:"todo"},step.todo) :
          div("actions",button("Go to "+views[step.view][0],()=>go(step.view),"primary","arrow")));
      return;
    }
    const s = await api.get("/overview");
    const [[currency,amount]=["PKR","0"]] = Object.entries(s.exposure);
    box.replaceChildren(bar(at),el("small",{className:"count"},"Walkthrough complete"),
      el("h2",{},number(s.sellable)+" sellable + "+number(s.held)+" held = "+number(s.on_site)+" on site"),
      note(number(s.held_by_source.supplier)+" held bottles arrived damaged and "+number(s.held_by_source.customer)+
        " came back from the customer. You have "+money(currency,amount)+" to raise with the supplier, for damage on arrival and the confirmed shortage only."),
      div("actions",button("Trace the stock movements",()=>go("movements"),"primary","movements"),
        button("Review the supplier amount",()=>go("reconciliation"),"secondary","reconciliation")));
  })().catch(()=>{ if (box.isConnected) box.replaceChildren(note("Progress is unavailable. Refresh this page to try again.")); });
  return box;
}

// Any business request counts as activity. This one leaves a half-filled form alone.
async function keep() {
  reminder.hidden = true;
  const response = await fetch("/api/v1/businesses/"+current.business+"/warehouses",{headers:{"X-Workspace":current.run}}).catch(()=>null);
  if (response?.status===401) open?.end(true);
}

function remind(seconds) {
  if (seconds>WARN) { reminder.hidden = true; return; }
  if (!reminder.hidden) return;
  reminder.replaceChildren(strong("Still there?"),note("This workspace closes in about two minutes unless you continue."),
    button("Keep it open",keep));
  reminder.hidden = false;
}

function enter(session) {
  const closes = new Intl.DateTimeFormat(undefined,{hour:"2-digit",minute:"2-digit"}).format(new Date(session.expires*1000));
  current = session;
  open = workspace(session,{
    help:"Check your connection and try again.",
    role:"Demonstration",
    exit:"End demonstration",
    mode:session.populated?"Interactive demo":"Guided walkthrough",
    status:el("span",{className:"closes"},"Available until "+closes),
    leave:expired=>leave(expired,session), guide
  });
  // Keeps the service awake while this page is open. It does not count as activity.
  beat = setInterval(async()=>{
    const now = await status().catch(()=>null);
    if (!now || !open) return;
    if (now.run!==session.run) open.end(true);
    else remind(now.idle_left);
  },BEAT);
}

async function prepare() {
  document.title = "Preparing your workspace · DistriSuite";
  gate(el("h1",{},"Preparing your workspace"),el("p",{role:"status"},"Setting up a private warehouse with sample data. This usually takes less than half a minute."),
    div("progress"),home());
  let misses = 0;
  for (;;) {
    const session = await status().catch(()=>null);
    if (session?.state==="ready") return enter(session);
    if (session?.state==="ended") return choose(session.reason==="failed"?"Workspace unavailable":gone,
      endedMessage(session.reason)+" You can start a fresh demonstration.");
    if (session?.state==="none") return choose("Choose a demonstration","Each one opens a private workspace with fictional data.");
    if (!session && ++misses>=5) return choose("Workspace unavailable","The demonstration service is not responding. Please try again in a moment.");
    await new Promise(resolve=>setTimeout(resolve,1000));
  }
}
prepare();
