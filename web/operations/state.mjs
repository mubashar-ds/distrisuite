import { number, money } from "./format.mjs";

export const views = {
  overview:["Overview","inventory:read"],
  purchasing:["Purchasing","invoices:read"],
  receiving:["Receiving","receipts:post"],
  inventory:["Inventory","inventory:read"],
  reconciliation:["Supplier reconciliation","reconciliation:read"],
  sales:["Sales","sales:read"],
  returns:["Customer returns","returns:post"],
  movements:["Stock movements","movements:read"]
};

export function screens(operations) {
  return Object.keys(views).filter(key => operations.includes(views[key][1]));
}

export function latest(paint) {
  let version = 0;
  return async load => {
    const current = ++version;
    paint({loading:true});
    try {
      const data = await load();
      if (version === current) paint({data});
    } catch (error) {
      if (version === current) paint({error});
    }
  };
}

export function eligible(units, damaged, remaining) {
  return BigInt(units)>0n && BigInt(units)<=BigInt(remaining) &&
    BigInt(damaged)>=0n && BigInt(damaged)<=BigInt(units);
}

export const invoicePath = ref => "/purchase-invoices/" + ref;
export const salePath = ref => "/sales/" + ref;

// Describe a journaled request in business terms. The request itself is never rebuilt from this.
export function pendingSummary({path, body}, names={}) {
  const name = (kind,code) => names[kind]?.(code) ?? code;
  const [,resource,ref,action] = path.split("/");
  const invoice = resource==="purchase-invoices";
  const place = () => ["Warehouse",name("warehouse",body.warehouse)];
  const lines = detail => body.lines.map(l=>[name("product",l.sku),
    number(l.packs)+" × "+l.pack+" ("+number(l.factor)+") = "+number(BigInt(l.packs)*BigInt(l.factor))+" units · "+detail(l)]);
  const priced = l => money(body.currency,l.unit_price)+" per unit";
  if (action==="closure")
    return [["Delivery closure",ref],["Effect","Units still outstanding become confirmed missing"]];
  if (action==="receipts")
    return [["Receipt",body.receipt_ref],["Purchase invoice",ref],place(),...lines(l=>number(l.damaged)+" damaged")];
  if (action==="returns")
    return [["Customer return",body.return_ref],["Sale",ref+" · Line "+body.line_no],
      ["Returned units",number(body.returned_units)],["Damaged units",number(body.damaged_units)]];
  if (invoice) return [["Purchase invoice",body.invoice_ref],["Supplier",name("supplier",body.supplier)],...lines(priced)];
  return [["Sale",body.sale_ref],place(),...lines(priced)];
}

export async function loadData(api, operations, view, filters = {}) {
  const allowed = op => operations.includes(op);
  const list = (op, path, query) => allowed(op) ? api.all(path,query) : [];
  const purchase = ["purchasing","receiving","reconciliation"].includes(view);
  const recent = ["overview","inventory"].includes(view);
  const ledger = ["movements","returns"].includes(view);
  const [stock,moves,products,warehouses,suppliers,invoices,sales,summary,discrepancies] =
    await Promise.all([
      view==="inventory" ? list("inventory:read","/inventory/balances") : [],
      recent && allowed("movements:read") ? api.get("/recent-movements") :
        ledger ? list("movements:read","/inventory/movements",view==="returns"?{kind:"return"}:filters) : [],
      list("skus:read","/skus"),
      purchase && view!=="receiving" ? [] : list("warehouses:read","/warehouses"),
      purchase ? list("suppliers:read","/suppliers") : [],
      purchase ? list("invoices:read","/purchase-invoices") : [],
      ["sales","returns"].includes(view) ? list("sales:read","/sales") : [],
      view==="overview" ? api.get("/overview") : null,
      view==="reconciliation" ? list("reconciliation:read","/supplier-discrepancies") : []
    ]);
  return {stock,moves,products,warehouses,suppliers,invoices,sales,summary,discrepancies};
}

export async function details(api, data, state) {
  const {view, ref} = state;
  if (["purchasing","receiving","reconciliation"].includes(view) && data.invoices.length) {
    const open = view==="receiving" && !ref ? await api.all("/supplier-discrepancies",{closed:false}) : [];
    const pending = open.find(line=>line.outstanding!=="0") || open[0];
    const path = invoicePath(ref || pending?.invoice_ref || data.invoices.at(-1).invoice_ref);
    data.review = await api.get(path+"/reconciliation");
    if (view==="receiving") {
      data.receivingLine = data.review.closed ? undefined :
        data.review.lines.find(line=>BigInt(line.outstanding)>0n)?.line_no;
    }
    if (view==="purchasing") data.invoice = await api.get(path);
  }
  if (["sales","returns"].includes(view) && data.sales.length) {
    const path = salePath(ref || data.sales.at(-1).sale_ref);
    data.sale = await api.get(path);
    if (view==="returns") data.eligibility = await api.get(path+"/returnable-lines");
  }
  const products = ["sales","purchasing"].includes(view) ? data.products :
    view==="receiving" && data.receivingLine!=null ? data.review.lines : [];
  data.packs = Object.create(null);
  const keys = [...new Set(products?.map(p=>p.sku))];
  // Bound parallel requests to the local pool. Only immutable catalogues are cached.
  for (let i=0;i<keys.length;i+=4) {
    await Promise.all(keys.slice(i,i+4).map(async sku=>{
      data.packs[sku] = await api.all("/skus/"+sku+"/packaging");
      if (!data.packs[sku].length) throw Error("MISSING_PACKAGING");
    }));
  }
  return data;
}
