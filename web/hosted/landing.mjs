import { status, start, live, startMessage, endedMessage, ending, recall, forget } from "./visitor.mjs";

const notice = document.querySelector("#notice");
const dialog = document.querySelector("#switch");
const changed = document.querySelector("#changed");
const buttons = [...document.querySelectorAll("[data-mode]")];
let chosen, agreed;

function show(text, link, resume=false) {
  notice.classList.toggle("resume",resume);
  notice.replaceChildren(text+" ");
  if (link) notice.append(Object.assign(document.createElement("a"),link));
  notice.hidden = false;
}

async function open(mode, replace) {
  chosen = mode;
  for (const button of buttons) button.disabled = true;
  try {
    await start(mode,replace);
    location.assign("/demo");
  } catch (error) {
    const session = ["WORKSPACE_ACTIVE","WORKSPACE_CHANGED"].includes(error.message) && await status().catch(()=>null);
    if (live(session)) {
      // Agreeing applies to this workspace only. If another tab opens a newer one, ask again.
      agreed = session.run;
      changed.hidden = error.message!=="WORKSPACE_CHANGED";
      dialog.showModal();
    } else {
      show(startMessage(error.message,error.seconds),{href:"/example",textContent:"Open the sample report"});
      notice.scrollIntoView({block:"nearest"});
    }
    for (const button of buttons) button.disabled = false;
  }
}

// Buttons start disabled, so an early click is never silently lost.
for (const button of buttons) {
  button.onclick = () => open(button.dataset.mode);
  button.disabled = false;
}
document.querySelector("#cancel").onclick = () => dialog.close();
document.querySelector("#replace").onclick = () => { dialog.close(); open(chosen,agreed); };

async function refresh() {
  // Read first. A workspace opened in another tab meanwhile keeps its own reminder.
  const noted = recall();
  const session = await status().catch(()=>null);
  if (!session) return;
  const reason = ending(session,noted);
  if (session.state==="ended" && noted) forget(noted.run);
  if (live(session))
    show("You have a workspace open.",{href:"/demo",textContent:"Return to your workspace"},true);
  else if (reason) show(endedMessage(reason)+" You can start a new one below.");
  else if (!session.available) show(startMessage("CAPACITY_REACHED",60),{href:"/example",textContent:"Open the sample report"});
}
// The browser may restore this page from memory with its buttons still disabled.
window.onpageshow = event => {
  if (event.persisted) for (const button of buttons) button.disabled = false;
  refresh();
};
