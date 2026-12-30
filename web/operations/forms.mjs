import { el, div, field, select, option, panel, note, button, pair } from "./ui.mjs";
import { eligible, invoicePath, salePath } from "./state.mjs";
import { number } from "./format.mjs";

const ref = name => el("input",{name, required:true, maxLength:80, pattern:"[A-Za-z0-9][A-Za-z0-9._\\-]{0,79}",
  title:"Start with a letter or digit. Use letters, digits, periods, dashes or underscores."});
const count = name => el("input",{name,inputMode:"numeric",pattern:"[1-9][0-9]{0,9}",required:true,
  title:"Whole packs from 1 to 2147483647 without leading zeros"});

export function conversion(packs,factor,damaged) {
  if (!/^[1-9][0-9]{0,9}$/.test(packs) || BigInt(packs)>2147483647n)
    return {error:"Enter 1 to 2,147,483,647 whole packs."};
  if (!/^(0|[1-9][0-9]{0,18})$/.test(damaged))
    return {error:"Enter damaged base units, including zero if none."};
  const physical = BigInt(packs)*BigInt(factor);
  if (BigInt(damaged)>physical) return {error:"Damage cannot exceed "+number(physical)+" physical units."};
  return {physical,sellable:physical-BigInt(damaged)};
}
const units = (name, zero=false) => el("input",{name, required:true,inputMode:"numeric",maxLength:19,
  pattern:zero?"0|[1-9][0-9]{0,18}":"[1-9][0-9]{0,18}",value:zero?"0":"",title:"Whole base units without leading zeros"});
const price = () => el("input",{name:"price",inputMode:"decimal",required:true,
  pattern:"(0|[1-9][0-9]{0,11})(\\.[0-9]{1,4})?",title:"Enter a decimal price with up to four decimal places."});
const warehouse = data => field("Warehouse",select("warehouse",data.warehouses.map(w=>[w.warehouse,w.name])));
const packLabel = p => p.pack+" × "+number(p.factor);
const packValues = (pack,values) => ({...pack, packs:Number(values.packs)});
const lineOptions = (lines,product) => lines.map(l=>[l.line_no,"Line "+l.line_no+" · "+product(l.sku)]);

function entry(ctx, title, help, fields, build, samples=[], preview) {
  const error = div("error");
  error.setAttribute("role","alert");
  const form = el("form",{},div("fields",fields),preview && el("output",{className:"preview","aria-live":"polite"}),error,div("actions",
    el("button",{className:"primary",type:"submit"},"Review "+title),
    samples.map(([name,values])=>button(name,()=>{
      for (const [key,value] of Object.entries(values)) {
        const input = form.elements.namedItem(key);
        input.value=value;
        input.dispatchEvent(new Event("change"));
      }
      error.textContent="";
      update();
    },"secondary"))));
  const values = ()=>Object.fromEntries(new FormData(form));
  const output = form.querySelector("output");
  function update() {
    error.textContent="";
    if (preview) output.textContent=preview(values());
  }
  form.oninput=form.onchange=update;
  update();
  form.onsubmit = event => {
    event.preventDefault();
    error.textContent="";
    const v = values();
    if (v.packs && BigInt(v.packs)>2147483647n) {
      error.textContent="Use at most 2,147,483,647 packs.";
      return;
    }
    const result = build(v);
    if (typeof result==="string") { error.textContent=result; return; }
    const summary = [...form.querySelectorAll("label")].map(label=>{
      const input=label.control;
      return pair(label.firstChild.textContent,input.selectedOptions?.[0]?.text ?? input.value);
    });
    if (preview) summary.push(pair("Expected",output.textContent));
    ctx.confirm({title,...result},summary);
  };
  return panel("Record "+title,note(help),form);
}

export function tradeForm(ctx, sale) {
  const {data,product} = ctx;
  const pack = select("pack",[]);
  const change = () => pack.replaceChildren(...data.packs[sku.value].map((p,i)=>option(i,packLabel(p))));
  const sku = select("sku",data.products.map(p=>[p.sku,product(p.sku)]),null,change);
  change();
  const name = sale?"sale":"invoice";
  const sample = sale?{ref:"SO-1",warehouse:"A",packs:20,price:"600"}:{ref:"INV-PK-001",supplier:"S1",packs:100,price:"500"};
  return entry(ctx,name,sale?"Dispatch reduces sellable stock immediately. Enter the selling price per base unit.":
    "Record what the supplier billed. Stock changes only when goods are received.",[
    field(sale?"Sale reference":"Invoice reference",ref("ref")),
    sale?warehouse(data):field("Supplier",select("supplier",data.suppliers.map(s=>[s.supplier,s.name]))),
    field("Product",sku),field("Pack size",pack),field("Number of packs",count("packs")),
    field(sale?"Selling price / base unit":"Purchase price / base unit",price()),field("Currency",select("currency",["PKR","USD","EUR","GBP","AED","SAR","QAR","OMR","KWD","BHD"].map(c=>[c,c])))
  ],v=>({
    path:sale?"/sales":"/purchase-invoices",
    body:{...(sale?{sale_ref:v.ref,warehouse:v.warehouse}:{invoice_ref:v.ref,supplier:v.supplier}),
      currency:v.currency,lines:[{sku:v.sku, ...packValues(data.packs[v.sku][v.pack],v),unit_price:v.price}]},
    warning:sale?"This dispatch will withdraw sellable units.":"This invoice will be permanent. It creates no physical stock."
  }),ctx.populated?[]:[["Load sample "+name,{...sample,sku:"00001",pack:0,currency:"PKR"}]],
    v=>{
      const {factor}=data.packs[v.sku][v.pack];
      const result=conversion(v.packs,factor,"0");
      return result.error || number(result.physical)+" base units "+(sale?"to dispatch":"to bill · No stock change");
    });
}

export function receivingForm(ctx) {
  const {data, product} = ctx;
  const {lines,invoice_ref:id} = data.review;
  if (data.receivingLine==null)
    return panel("Fully received",note("No units are outstanding. The delivery remains open until explicitly closed."));
  const byNumber = new Map(lines.map(row=>[String(row.line_no),row]));
  const pack = select("pack",[]);
  const change = () => pack.replaceChildren(...data.packs[byNumber.get(line.value).sku].map((p,i)=>option(i,packLabel(p))));
  const line = select("line",lineOptions(lines,product),data.receivingLine,change);
  change();
  function estimate(v) {
    const source = byNumber.get(v.line);
    const choice = data.packs[source.sku][v.pack];
    if (!choice) return {error:"Choose a pack size."};
    const result = conversion(v.packs,choice.factor,v.damaged);
    if (result.error) return result;
    const unit = data.products.find(p=>p.sku===source.sku).base_unit;
    const label = qty=>unit+(BigInt(qty)===1n?"":unit==="box"?"es":"s");
    const amount = qty=>number(qty)+" "+label(qty);
    const packs = choice.pack==="carton" ? (v.packs==="1"?" carton":" cartons") : " "+choice.pack;
    const text = number(v.packs)+packs+" × "+amount(choice.factor)+
      " = "+number(result.physical)+" physical "+label(result.physical)+
      " · "+number(v.damaged)+" damaged · "+number(result.sellable)+" expected sellable";
    if (result.physical>BigInt(source.outstanding))
      return {error:"Only "+amount(source.outstanding)+" outstanding on this line."};
    return {text};
  }
  return entry(ctx,"receipt","Count all packs delivered, including damaged goods. Enter damage in individual base units.",[
    field("Receipt reference",ref("ref")),warehouse(data),field("Invoice line",line),field("Pack size",pack),
    field("Packs delivered",count("packs")),field("Damaged base units",units("damaged",true))
  ],v=>{
    const source = byNumber.get(v.line);
    const {error}=estimate(v);
    if (error) return error;
    return {path:invoicePath(id)+"/receipts",body:{receipt_ref:v.ref,warehouse:v.warehouse,
      lines:[{invoice_line_no:source.line_no,sku:source.sku,...packValues(data.packs[source.sku][v.pack],v),damaged:v.damaged}]},
      warning:"This receipt will add physical stock against "+id+". Damaged units will be held."};
  },!ctx.populated && id==="INV-PK-001" && byNumber.get("1")?.sku==="00001"?[
    ["Load first delivery",{ref:"GR-1",line:1,warehouse:"A",pack:0,packs:60,damaged:"12"}],
    ["Load second delivery",{ref:"GR-2",line:1,warehouse:"A",pack:0,packs:38,damaged:"4"}]
  ]:[],v=>{
    const {text,error}=estimate(v);
    return error || "Preview · "+text;
  });
}

export function returnForm(ctx) {
  const {data,product} = ctx;
  const {lines,sale_ref:id} = data.eligibility;
  const available = lines.filter(l=>l.remaining_returnable_units!=="0");
  if (!available.length) return panel("Inspection complete",note("All sold units have already been returned."));
  return entry(ctx,"return","Include damaged units in the total. Restock only inspected goods fit for sale.",[
    field("Return reference",ref("ref")),field("Sold line",select("line",lineOptions(available,product))),
    field("Total returned units",units("returned")),field("Damaged returned units",units("damaged",true))
  ],v=>{
    const source = lines[v.line-1];
    if (!eligible(v.returned,v.damaged,source.remaining_returnable_units))
      return "Check the remaining eligible units and make sure damage is within the returned quantity.";
    return {path:salePath(id)+"/returns",body:{return_ref:v.ref,line_no:source.line_no,
      returned_units:v.returned,damaged_units:v.damaged},
      warning:"This inspection against "+id+" will update the original warehouse. Customer damage stays separate from supplier exposure."};
  },!ctx.populated && id==="SO-1"?[["Load sample return",{ref:"RT-1",returned:"10",damaged:"2"}]]:[]);
}
