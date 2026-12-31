// Progress comes from recorded documents, so a refresh or second tab stays in step.
export const steps = [
  {view:"purchasing",title:"Record the supplier’s bill",
    why:"Mehran Beverages has billed 100 cartons, or 1,200 bottles, at PKR 500 each. A bill is a request for payment. It adds nothing to stock.",
    todo:"Choose “Load sample invoice”, review it and confirm."},
  {view:"receiving",title:"Count the first truck",
    why:"Sixty cartons arrive and twelve bottles are broken. They stay on site but are held, so nobody can sell them.",
    todo:"Choose “Load first delivery”, review it and confirm."},
  {view:"receiving",title:"Count the second truck",
    why:"Thirty-eight cartons arrive with four more broken bottles. That leaves 24 bottles outstanding. They may still be on their way.",
    todo:"Choose “Load second delivery”, review it and confirm."},
  {view:"receiving",title:"Close the delivery",
    why:"The supplier confirms nothing more is coming. The 24 outstanding bottles become a confirmed shortage. Stock stays the same because they never arrived.",
    todo:"Choose “Close delivery” at the bottom of the page and confirm."},
  {view:"sales",title:"Dispatch a sale",
    why:"A customer orders 20 cartons at PKR 600 a bottle. Only sellable bottles can leave, so held stock cannot be promised by mistake.",
    todo:"Choose “Load sample sale”, review it and confirm."},
  {view:"returns",title:"Inspect what came back",
    why:"The customer returns ten bottles. Eight are fit to sell again and two are damaged. Customer damage is never charged to the supplier.",
    todo:"Choose “Load sample return”, review it and confirm."}
];

export function position({invoiced, received, outstanding, closed, sold, returned}) {
  if (!invoiced) return 0;
  if (!closed) {
    if (BigInt(received)===0n) return 1;
    if (BigInt(outstanding)>24n) return 2;
    return 3;
  }
  if (!sold) return 4;
  return returned ? 6 : 5;
}

export async function facts(api) {
  const ref = "INV-PK-001";
  const [invoices,sales,returns] = await Promise.all([
    api.all("/purchase-invoices",{}),api.all("/sales",{}),api.all("/inventory/movements",{kind:"return"})]);
  const invoiced = invoices.some(row=>row.invoice_ref===ref);
  const review = invoiced ? await api.get("/purchase-invoices/"+ref+"/reconciliation") : {};
  return {invoiced, received:review.received, outstanding:review.outstanding, closed:review.closed,
    sold:sales.length>0, returned:returns.length>0};
}
