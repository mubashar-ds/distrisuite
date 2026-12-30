import { el, div, strong, badge, button, link, icon, note, panel, table, field, select, pair } from "./ui.mjs";
import { number as n, money, signed, timestamp, title } from "./format.mjs";
import { tradeForm, receivingForm, returnForm } from "./forms.mjs";
import { invoicePath } from "./state.mjs";

export const date = (value,zone) => el("details",{className:"audit"},
  el("summary",{},el("time",{dateTime:value},timestamp(value,zone))),
  el("small",{},"UTC · "+value));
const status = row => row.closed?badge("Closed","green"):badge("Open","amber");
const item = (name,sub) => div("item",strong(name),el("small",{},sub));
const stat = (label,value,tone="") => div("stat "+tone,el("span",{},label),strong(value));
const pack = row => n(row.packs)+" × "+row.pack+" ("+n(row.factor)+")";
const exposureNote = "Potential supplier exposure covers inbound damage and confirmed shortages only. No claim or credit has been approved.";
const action = (label,fn) => button(label,fn,"secondary","arrow");

function activity(ctx, rows) {
  const group = div("activity");
  let shown=0;
  function more() {
    const next = rows.slice(shown,shown+25);
    const section = table(["Source","Operation","Product","Warehouse","#Sellable","#Held","Recorded at"],next.map(m=>{
      const canRead = ctx.can(({receipt:"receipts:read",return:"returns:read",sale:"sales:read"})[m.kind]);
      return [
        div("source",div("symbol "+m.kind,icon(m.kind)),div("item",canRead?link(m.source_ref,()=>ctx.evidence(m)):strong(m.source_ref),
          el("small",{},"Line "+m.line_no))),
        badge(title(m.kind),m.kind==="receipt"?"green":m.kind==="return"?"amber":"neutral"),
        item(ctx.product(m.sku),m.sku), ctx.warehouse(m.warehouse),
        el("b",{className:BigInt(m.sellable_delta)<0n?"negative":"positive"},signed(m.sellable_delta)),
        signed(m.held_delta), date(m.posted_at,ctx.zone)
      ];
    }),"No movements match this view. Check the filters or receive a delivery.","ledger");
    group.append(section);
    if (shown) section.focus();
    shown+=next.length;
    if (shown<rows.length) {
      const load=button("Show more movements · "+shown+" of "+rows.length,()=>{load.remove();more();},"secondary");
      group.append(load);
    }
  }
  more();
  return group;
}

function overview(ctx) {
  const {data:{summary:s,moves},go,can} = ctx;
  const metrics = [
    ["Sellable",s.sellable,"check","Available for dispatch","green"],
    ["Held stock",s.held,"hold","Unavailable for sale","amber"],
    ["Physical stock",s.on_site,"warehouse","Sellable + held","blue"]
  ];
  const financial = can("reconciliation:read");
  return [
    div("metrics",metrics.map(([label,value,key,hint,tone])=>
      button(div("metric",div("row",div("source",div("symbol "+tone,icon(key)),label),icon("arrow")),
        strong(n(value)),el("small",{},hint)),()=>go("inventory"),"card"))),
    div("attribution",strong("Held stock · "+n(s.held)),
      el("span",{},"Supplier deliveries "+n(s.held_by_source.supplier)),
      el("span",{},"Customer returns "+n(s.held_by_source.customer)),
      s.held_by_source.other!=="0" && strong("Unattributed change "+signed(s.held_by_source.other))),
    financial && div("split",
      panel("Delivery exceptions",
        ...[["Pending delivery",s.outstanding,"receiving"],["Confirmed missing",s.missing,"reconciliation"],
          ["Damaged on arrival",s.damaged,"reconciliation"]].map(([label,value,target])=>
            button(div("row",label,div("source",strong(n(value)+" units"),icon("arrow"))),()=>go(target),"exception"))),
      el("section",{className:"exposure"},div("row",el("h2",{},"Potential supplier exposure"),icon("reconciliation")),
        Object.keys(s.exposure).length ? Object.entries(s.exposure).map(([c,value])=>
          div("currency",strong(money(c,value)),
            pair("Inbound damage",money(c,s.damage_value[c])),
            pair("Confirmed shortage",money(c,s.shortage_value[c])))) : strong("No invoices"),
        note("Subject to supplier review · Excludes customer damage"),
        link("Review discrepancies →",()=>go("reconciliation")))),
    panel(null,div("row",el("h2",{},"Recent stock activity"),link("All movements →",()=>go("movements"))),
      activity(ctx,moves)),
    !moves.length && financial && !ctx.guided && panel("Start the distribution walkthrough",
      note("Record the sample invoice, receive two deliveries, then follow the goods through dispatch and inspection."),
      button("Open purchasing",()=>go("purchasing"),"primary","purchasing"))
  ];
}

function documents(ctx, sale) {
  const {data,go,warehouse,supplier} = ctx;
  const rows = sale?data.sales:data.invoices;
  const name = sale?"Sale":"Invoice";
  const doc = sale?data.sale:data.invoice;
  const label = sale?"Gross sale value":"Invoice total";
  const view = sale?"sales":"purchasing";
  return [
    panel(name+" register",table([name,sale?"Warehouse":"Supplier","Currency","#Lines","Recorded at"],
      rows.slice().reverse().map(r=>{
        const id = sale?r.sale_ref:r.invoice_ref;
        return [link(id,()=>go(view,id)),sale?warehouse(r.warehouse):supplier(r.supplier),r.currency,n(r.line_count),date(r.posted_at,ctx.zone)];
      }),"No "+name.toLowerCase()+"s yet. Use the form below to record the first one.")),
    doc && panel(null,div("row",el("h2",{},sale?doc.sale_ref:doc.invoice_ref),
      sale?badge("Dispatched","green"):status(data.review)),
      div("row",note(sale?warehouse(doc.warehouse):supplier(doc.supplier)),date(doc.posted_at,ctx.zone)),
      table(["Product","Packaging",sale?"#Withdrawn":"#Billed",sale?"#Selling price / unit":"#Purchase price / unit",...(sale?["#Line value"]:[])],
        doc.lines.map(l=>[item(ctx.product(l.sku),l.sku),pack(l),n(l.units),money(doc.currency,l.unit_price),
          ...(sale?[money(doc.currency,l.line_value)]:[])])),
      div("total",pair(label,money(doc.currency,doc.total))),
      note(sale?"Gross value is the selling price of the goods dispatched. Payments, refunds and profit are not tracked here.":
        "This invoice records billing only. Receive goods to change stock."),
      div("actions",sale?action("Inspect a return",()=>go("returns",doc.sale_ref)):
        action("Open receiving",()=>go("receiving",doc.invoice_ref)),
        sale && action("Warehouse dispatches",()=>go("movements",null,{kind:"sale",warehouse:doc.warehouse})))),
    ctx.can(sale?"sales:post":"invoices:post") && tradeForm(ctx,sale)
  ];
}

function chooser(ctx, sale=false) {
  const {data,state,go} = ctx;
  const id = sale?"sale_ref":"invoice_ref";
  const records = sale?data.sales:data.invoices;
  return field(sale?"Select sale":"Select invoice",select(id,records.map(r=>[r[id],r[id]+" · "+
    (sale?ctx.warehouse(r.warehouse):ctx.supplier(r.supplier))]),(sale?data.sale:data.review)[id],e=>go(state.view,e.target.value)));
}

function reconciliation(ctx, receiving) {
  const {data,go,confirm} = ctx;
  const r = data.review;
  if (!r) return panel("No purchase invoices", note("Record the supplier bill before receiving goods."),
    action("Open purchasing",()=>go("purchasing")));
  const id=r.invoice_ref;
  return [
    !receiving && panel("Supplier discrepancies",note(exposureNote),
      table(["Invoice","Supplier","Product","Delivery","#Damage","#Missing","#Potential exposure"],
        data.discrepancies.map(l=>[link(l.invoice_ref,()=>go("reconciliation",l.invoice_ref)),ctx.supplier(l.supplier),
          ctx.product(l.sku),status(l),n(l.damaged),n(l.confirmed_shortage),money(l.currency,l.potential_exposure)]))),
    panel(null,div("row",chooser(ctx),status(r)),
      div("stats",stat("Billed",n(r.billed)),stat("Received",n(r.received)),stat("Outstanding",n(r.outstanding)),
        stat("Confirmed missing",n(r.confirmed_shortage),"warn")),
      table(["Invoice line","#Billed","#Received","#Inbound damage","#Outstanding","#Missing",...(!receiving?["#Purchase / unit","#Potential exposure"]:[])],
        r.lines.map(l=>[item(ctx.product(l.sku),"Line "+l.line_no+" · "+l.sku),n(l.billed),n(l.received),n(l.damaged),
          n(l.outstanding),n(l.confirmed_shortage),...(!receiving?[money(l.currency,l.unit_price),money(l.currency,l.potential_exposure)]:[])])),
      receiving?note(r.closed?"Delivery closed. No additional receipts can be posted.":"Outstanding goods remain pending until explicit closure."):
        div("totals",pair("Inbound damage · "+n(r.damaged)+" units",money(r.currency,r.damage_value)),
          pair("Confirmed shortage · "+n(r.confirmed_shortage)+" units",money(r.currency,r.shortage_value)),
          pair("Potential exposure",money(r.currency,r.potential_exposure))),
      div("actions",receiving?action("Supplier reconciliation",()=>go("reconciliation",id)):action("Receiving",()=>go("receiving",id)),
        action("View inventory",()=>go("inventory")))),
    receiving && !r.closed && receivingForm(ctx),
    receiving && !r.closed && ctx.can("deliveries:close") && panel("Close delivery",
      note("Confirm the supplier has finished delivering. Closure is permanent. Outstanding units become confirmed shortages. Physical stock stays unchanged."),
      button("Close delivery",()=>confirm({title:"delivery closure",path:invoicePath(id)+"/closure",body:{},
        warning:"Closure is permanent. Any outstanding units at posting will become confirmed missing."},
        [pair("Invoice",id),pair("Currently outstanding",n(r.outstanding))]),"caution"))
  ];
}

function inventory(ctx) {
  const {data,go} = ctx;
  return [panel("Warehouse balances",note("Only sellable goods can be dispatched. Held goods remain physically on site."),
    table(["Product","Warehouse","Base unit","#Sellable","#Held stock","#Physical stock","History"],
      data.stock.map(r=>[item(r.product_name,r.sku),ctx.warehouse(r.warehouse),r.base_unit,n(r.sellable),
        n(r.held),strong(n(r.on_site)),link("Movements",()=>go("movements",null,{warehouse:r.warehouse,sku:r.sku}))]),
      "No stock movements yet. Receive a delivery to see warehouse balances.")),
    panel("Latest movements",activity(ctx,data.moves))];
}

function returns(ctx) {
  const {data,go,warehouse} = ctx;
  if (!data.sale) return panel("No sales to inspect",note("Dispatch goods before recording a customer return."),action("Open sales",()=>go("sales")));
  return [panel(null,chooser(ctx,true),note("Goods return to "+warehouse(data.sale.warehouse)+". Customer damage never increases supplier exposure."),
    table(["Sold line","#Sold","#Returned","#Returnable quantity"],data.eligibility.lines.map(l=>[
      item(ctx.product(l.sku),"Line "+l.line_no+" · "+l.sku),n(l.sold_units),n(l.previously_returned_units),strong(n(l.remaining_returnable_units))]))),
    returnForm(ctx),
    panel("Inspected returns · All assigned warehouses",activity(ctx,data.moves.filter(m=>m.kind==="return").reverse()))];
}

function movements(ctx) {
  const {state:{filters},go,data} = ctx;
  const choices = (name,list)=>select(name,[["","All"],...list],filters[name]);
  const bound = name => el("input",{name,value:filters[name]||"",placeholder:"2026-12-30T00:00:00Z"});
  const form=el("form",{},div("fields",
    field("Warehouse",choices("warehouse",data.warehouses.map(w=>[w.warehouse,w.name]))),
    field("Product",choices("sku",data.products.map(p=>[p.sku,p.product_name]))),
    field("Operation",choices("kind",["opening","receipt","sale","return"].map(k=>[k,title(k)]))),
    field("From · inclusive",bound("start")),field("Until · exclusive",bound("end"))),
    note("Enter date and time like 2026-12-30T09:00:00+05:00. End with Z for UTC or with your offset."),
    div("actions",el("button",{type:"submit",className:"primary"},"Apply filters"),button("Clear",()=>go("movements"),"secondary")));
  form.onsubmit = event => {event.preventDefault(); go("movements",null,Object.fromEntries(new FormData(form)));};
  const help = "Newest posting time first. Signed changes are shown in base units.";
  return [panel("Filter history",form),panel("Stock ledger",note(n(data.moves.length)+" matching movements"),note(ctx.can("receipts:read")?
    help+" Select a source for its document.":help+" Document access is restricted."),activity(ctx,data.moves.slice().reverse()))];
}

export const render = {overview,purchasing:ctx=>documents(ctx,false),receiving:ctx=>reconciliation(ctx,true),
  inventory,reconciliation:ctx=>reconciliation(ctx,false),sales:ctx=>documents(ctx,true),returns,movements};
