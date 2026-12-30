import { login, connect, Failure, validCode } from "./api.mjs";
import { views, screens, latest, loadData, details, pendingSummary } from "./state.mjs";
import { el, div, button, panel, badge, pair, strong, note, field, icon, table } from "./ui.mjs";
import { number as n, title } from "./format.mjs";
import { render, date } from "./views.mjs";

const root = document.querySelector("#app");
const dialog = document.querySelector("#review");
const brand = () => div("brand",el("img",{src:"/mark.svg",alt:""}),"DistriSuite");
const mode = label => badge(label || "Synthetic demo","green");
const descriptions = {
  overview:"Stock and delivery exceptions across your assigned warehouses",
  purchasing:"Record supplier bills and inspect original invoice lines",
  receiving:"Match physical deliveries to billed quantities",
  inventory:"Available and held stock by warehouse",
  reconciliation:"Reconcile delivery gaps and damage by invoice currency",
  sales:"Dispatch sellable goods and review gross sale values",
  returns:"Inspect returns against the original sale",
  movements:"Trace physical changes to their source documents"
};
const errors = {
  INSUFFICIENT_SELLABLE_STOCK:"Insufficient sellable stock. Check inventory and reduce the quantity.",
  DUPLICATE_REFERENCE:"This reference already exists. Check the original document.",
  EXCESS_RECEIPT:"This receipt exceeds the remaining billed quantity.",
  EXCESS_RETURN:"The return exceeds the remaining eligible quantity.",
  EXCESS_DAMAGE:"Damage exceeds the physical quantity.",
  DELIVERY_CLOSED:"This delivery has already closed. Refresh for current figures.",
  INVALID_INPUT:"Check quantities, references, decimals and date formats.",
  INVALID_INTERVAL:"The end must be later than the start.",
  FORBIDDEN:"This operation is outside your permissions.",
  NOT_FOUND:"The document or warehouse is unavailable.",
  WORKSPACE_LIMIT:"This demonstration workspace has reached its entry limit. Existing records remain available.",
  TOO_MANY_REQUESTS:"Too many requests at once. Wait a few seconds and try again."
};
// The local launcher and the hosted demonstration open the same workspace.
const local = {
  help:"Check the local server and try again.",
  role:"Local operator",
  exit:"Sign out",
  leave:expired=>signIn(expired?"Session expired. Sign in again to recover any pending operation.":undefined)
};
function explain(error, help) {
  if (!(error instanceof Failure)) return "Could not complete the request. "+help;
  return (errors[error.message] || "Request failed. "+help) + (error.id?" · Request "+error.id:"");
}

function signIn(message="Use the temporary code you chose when starting the demo.") {
  document.title="Sign in · DistriSuite";
  dialog.close();
  dialog.oncancel=null;
  dialog.replaceChildren();
  const rule="Use 8–64 visible ASCII characters without spaces.";
  const code=el("input",{type:"password",required:true,autoComplete:"off"});
  const submit=el("button",{className:"primary"},"Open workspace");
  const alert=el("p",{role:"alert"},message);
  // Password fields silently discard line breaks before submit.
  code.onpaste = event => {
    if (/[\r\n]/.test(event.clipboardData.getData("text"))) {
      event.preventDefault();
      alert.textContent=rule;
    }
  };
  const form=el("form",{autoComplete:"off"},mode(),el("h1",{},"Distribution operations"),alert,field("Demo code",code),submit);
  root.replaceChildren(div("login",div("gate",brand(),form,note("Local session · Synthetic data only"))));
  code.focus();
  form.onsubmit = async event => {
    event.preventDefault();
    if (submit.disabled) return;
    if (!validCode(code.value)) {
      alert.textContent=rule;
      code.focus();
      return;
    }
    submit.disabled=true;
    try {
      const session=await login(code.value);
      workspace(session);
    } catch (error) {
      alert.textContent = [401,429].includes(error.status)?"Check your code and wait two seconds before retrying.":"Cannot open workspace. Check server and session storage.";
      code.value="";
      code.focus();
    } finally { submit.disabled=false; }
  };
}

function modal(heading,...body) {
  dialog.replaceChildren(el("h2",{id:"review-title"},heading),...body);
  if (!dialog.open) dialog.showModal();
  else dialog.querySelector("button")?.focus();
}
const closeButton = () => button("Close",()=>dialog.close(),"secondary");
function guide() {
  modal("Five-minute walkthrough",note("Start with a fresh manager session. Review and confirm each entry."),
    el("ol",{},[
      "Purchasing — fill the sample invoice for 100 cartons and record it.",
      "Open receiving — load the first delivery, then the second as a separate receipt. Compare damage and pending units.",
      "Close delivery once the supplier confirms completion. Review the shortage and potential exposure.",
      "Sales — fill and dispatch the sample sale of 20 cartons.",
      "Inspect a return — load the sample return. Ten bottles came back, two damaged.",
      "Compare Overview with Stock movements. Check that the supplier amount stayed unchanged."
    ].map(text=>el("li",{},text))),closeButton());
}

export function workspace(session, host=local) {
  const api=connect(session), writer=api.writer;
  const can=operation=>session.operations.includes(operation);
  const menu=screens(session.operations);
  let active=true, state, success, reads, names={};
  const expiry=setTimeout(()=>end(true),Math.max(0,session.expires*1000-Date.now()));
  function end(expired=false) {
    if (!active) return;
    active=false;
    clearTimeout(expiry);
    reads?.abort();
    host.leave(expired);
  }
  const main=el("main",{tabIndex:-1});
  const nav=el("nav",{id:"navigation","aria-label":"Workspace"});
  const sidebar=el("aside",{},brand(),nav,div("profile",div("avatar",session.actor[0].toUpperCase()),
    div("item",strong(title(session.actor)),el("small",{},host.role)),
    button(host.exit,()=>end(),"quiet","logout")));
  const toggle=button("Menu",()=>{
    const opened=nav.classList.toggle("open");
    toggle.setAttribute("aria-expanded",opened);
    if (opened) nav.querySelector("[aria-current]").focus();
  },"menu","menu");
  nav.onkeydown=event=>{
    if (event.key==="Escape" && nav.classList.contains("open")) {
      toggle.click();
      toggle.focus();
    }
  };
  toggle.setAttribute("aria-controls","navigation");
  toggle.setAttribute("aria-expanded","false");
  nav.onfocusout=event=>{
    if (!nav.contains(event.relatedTarget) && event.relatedTarget!==toggle) {
      nav.classList.remove("open");
      toggle.setAttribute("aria-expanded","false");
    }
  };
  const head=el("header",{},toggle,div("source",icon("warehouse"),session.name),div("actions",host.status,mode(host.mode || (session.populated?"Populated demo":"Guided demo")),
    !host.guide && !session.populated && can("invoices:post") && button("Walkthrough",guide,"secondary","guide")));
  root.replaceChildren(div("shell",sidebar,div("workspace",head,main)));
  const refresh=()=>go(state.view,state.ref,state.filters);
  function expired(error) {
    if (error.status!==401) return false;
    end(true);
    return true;
  }
  const load=latest(({loading,data,error})=>{
    if (!active || (error && expired(error))) return;
    const description=state.view==="overview" && !can("reconciliation:read")?
      "Stock in your assigned warehouse · Supplier reporting is restricted":descriptions[state.view];
    const heading=div("row heading",div("",el("h1",{},views[state.view][0]),note(description+" · "+session.time_zone)),
      button("Refresh",refresh,"secondary","refresh"));
    main.replaceChildren(heading);
    if (success) main.append(el("div",{role:"status",className:"notice"},icon("check"),success));
    if (writer.pending) main.append(panel("Posting result unconfirmed",
      note("No confirmation was received, so your last entry may already have been saved. New entries are paused until its result is known."),
      button("Review retry",()=>confirm(writer.pending,[],true))));
    if (loading) main.append(el("p",{role:"status",className:"empty"},"Loading current records…"));
    else if (error) main.append(panel("Current figures unavailable",el("p",{role:"alert"},explain(error,host.help)),
      div("actions",button("Retry",refresh),button("Clear filters",()=>go(state.view),"secondary"))));
    else {
      const ctx={state,can,guided:Boolean(host.guide),go,data,confirm,evidence,zone:session.time_zone,populated:session.populated,
        product:sku=>data.products.find(p=>p.sku===sku)?.product_name??sku,
        warehouse:id=>data.warehouses.find(w=>w.warehouse===id)?.name??id,
        supplier:id=>data.suppliers.find(s=>s.supplier===id)?.name??id};
      names=ctx;
      if (host.guide && !session.populated) main.append(host.guide(api.reader(reads.signal),state.view,go));
      main.append(...render[state.view](ctx).filter(Boolean));
    }
  });
  function go(view,ref=null,filters={},message="") {
    if (!active || !menu.includes(view) || writer.busy) return;
    state={view,ref,filters};
    success=message;
    document.title=views[view][0]+" · DistriSuite";
    nav.classList.remove("open");
    toggle.setAttribute("aria-expanded","false");
    nav.replaceChildren(...menu.map(key=>{
      const item=button(views[key][0],()=>go(key),"nav",key);
      if (key===view) item.setAttribute("aria-current","page");
      return item;
    }));
    main.focus({preventScroll:true});
    window.scrollTo(0,0);
    reads?.abort();
    reads=new AbortController();
    const reader=api.reader(reads.signal);
    const snapshot=state;
    load(async()=>{
      const data=await loadData(reader,session.operations,view,filters);
      return details(reader,data,snapshot);
    });
  }

  async function evidence(move) {
    if (move.kind==="sale") return go("sales",move.source_ref);
    const loading=note("Loading document…");
    modal("Source document",loading,closeButton());
    const current=()=>active && dialog.open && loading.isConnected;
    try {
      const receipt=move.kind==="receipt";
      const doc=await api.reader(reads.signal).get((receipt?"/receipts/":"/returns/")+move.source_ref);
      if (!current()) return;
      modal(move.source_ref,pair("Warehouse",doc.warehouse),date(doc.posted_at,session.time_zone),
        receipt?table(["Product","#Received","#Sellable","#Held"],doc.lines.map(l=>[l.sku,n(l.units),n(l.sellable),n(l.held)])):
          div("totals",pair("Returned",n(doc.returned_units)),pair("Restocked",n(doc.good_returned_units)),pair("Customer damage",n(doc.damaged_units))),
        div("actions",button(receipt?doc.invoice_ref:doc.sale_ref,()=>{dialog.close();go(receipt?"receiving":"returns",receipt?doc.invoice_ref:doc.sale_ref);}),closeButton()));
    } catch(error) { if(current() && !expired(error)) modal("Document unavailable",note(explain(error,host.help)),closeButton()); }
  }

  function confirm(op,summary,retry=false) {
    if (writer.pending && !retry) return confirm(writer.pending,[],true);
    const cancel=button("Cancel",()=>dialog.close(),"secondary");
    const post=button(retry?"Retry original":"Confirm posting",async()=>{
      if (writer.busy) return;
      post.disabled=cancel.disabled=true;
      dialog.oncancel=e=>e.preventDefault();
      let result;
      try {
        result=await (retry?writer.retry():writer.submit(op));
      } catch (error) {
        if (!active || expired(error)) return;
        if (writer.pending) {
          dialog.close();
          go(state.view,state.ref,state.filters);
        } else {
          modal("Posting failed",el("p",{role:"alert"},explain(error,host.help)),closeButton());
        }
        return;
      } finally { if (active) dialog.oncancel=null; }
      if (!active) return;
      dialog.close();
      if (result.receipt_ref) {
        const line=result.lines[0];
        go("receiving",result.invoice_ref,{},result.receipt_ref+" received · "+n(line.units)+" physical · "+n(line.sellable)+" sellable · "+n(line.held)+" held");
      } else if (result.return_ref) {
        go("returns",result.sale_ref,{},result.return_ref+" inspected · "+n(result.good_returned_units)+" restocked · "+n(result.damaged_units)+" held");
      } else if (result.sale_ref) go("sales",result.sale_ref,{},result.sale_ref+" dispatched · "+n(result.lines[0].units)+" sellable units withdrawn");
      else if (result.lines) go("purchasing",result.invoice_ref,{},result.invoice_ref+" recorded · Stock unchanged");
      else go("reconciliation",result.invoice_ref,{},"Delivery closed · "+result.invoice_ref+" · Stock unchanged");
    });
    modal(retry?"Check your last entry":"Review "+op.title,
      ...(retry?[note("This entry may already have been saved. Retrying sends the same entry again and will not record it twice.")]:[]),
      div("totals",retry?pendingSummary(op,names).map(([label,value])=>pair(label,value)):summary),
      note(retry?"If the retry is refused, the original may still have been saved. Look for this reference in the records before entering it again.":op.warning),
      div("actions",cancel,post));
    cancel.focus();
  }
  go("overview");
  return {refresh, end};
}
if (!document.documentElement.dataset.hosted) signIn();
