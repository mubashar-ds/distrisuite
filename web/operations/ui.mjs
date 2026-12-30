// User and API strings always enter the DOM as text.
export function el(tag, attrs={}, ...children) {
  const item = document.createElement(tag);
  for (const [key,value] of Object.entries(attrs)) {
    if (value === undefined || value === null) continue;
    if (key.startsWith("aria-") || key==="role") item.setAttribute(key, value);
    else item[key] = value;
  }
  item.append(...children.flat(Infinity).filter(child=>child!=null && child!==false));
  return item;
}
export const div = (className,...children) => el("div",{className},...children);
export const note = text => el("p",{},text);
export const strong = text => el("strong",{},text);
export const badge = (text, tone="neutral") => el("span",{className:"badge "+tone},text);
export const button = (text, onclick, className="primary", symbol) =>
  el("button",{className,onclick,type:"button"},symbol && icon(symbol),text);
export const link = (text, onclick) => button(text, onclick, "link");
export const panel = (title, ...children) => el("section",{className:"panel"},title && el("h2",{},title),...children);
export const empty = text => div("empty",icon("inventory"),text);
export const pair = (label,value) => div("pair",el("span",{},label),strong(value));
export const field = (text, input) => el("label",{},text,input);
export const option = (value,text) => el("option",{value},text);
export function select(name, options, value, onchange) {
  const input = el("select",{name,onchange}, options.map(([v,t])=>option(v,t)));
  if (value!=null) input.value = value;
  return input;
}
export function table(headers, rows, message, style="") {
  if (!rows.length) return empty(message);
  const label = index => headers[index].replace(/^#/,"");
  const cell = (tag,content,index) => el(tag,{className:headers[index].startsWith("#")?"num":""},
    tag==="td" && el("span",{className:"column","aria-hidden":"true"},label(index)),content);
  return el("div",{className:"scroll "+style,tabIndex:0,role:"region","aria-label":headers.map((_,i)=>label(i)).join(", ")},el("table",{},
    el("thead",{},el("tr",{},headers.map((h,i)=>cell("th",h.replace(/^#/,""),i)))),
    el("tbody",{},rows.map(row=>el("tr",{},row.map((x,i)=>cell("td",x,i)))))));
}

const paths = {
  overview:"M3 3h7v10H3z M14 3h7v6h-7z M3 17h7v4H3z M14 13h7v8h-7z",
  purchasing:"M5 21V3h14v18l-4-2-3 2-3-2z M9 8h6 M9 12h4",
  receiving:"M2 17V6h12v11H8 M14 9h4l4 5v3h-2 M14 17h2 M4 17a2 2 0 1 0 4 0a2 2 0 1 0-4 0 M16 17a2 2 0 1 0 4 0a2 2 0 1 0-4 0",
  inventory:"M3 7l9-5 9 5v10l-9 5-9-5z M3 7l9 5 9-5 M12 12v10 M8 5l9 5",
  reconciliation:"M3 4h14v7 M3 4v16h8 M7 9h6 M7 13h2 M13 16a4 4 0 1 0 8 0a4 4 0 1 0-8 0 M20 19l3 3",
  sales:"M2 4h3l3 12h11l3-9H6 M10 20h.2 M18 20h.2",
  returns:"M4 10h11a6 6 0 0 1 0 12h-4 M10 4l-6 6 6 6",
  movements:"M3 7h18l-4-4 M21 17H3l4 4",
  refresh:"M20 9a8 8 0 1 0 0 6 M20 4v5h-5",
  menu:"M3 6h18 M3 12h18 M3 18h18",
  warehouse:"M3 21V8l9-5 9 5v13z M7 21V11h10v10 M7 15h10",
  logout:"M10 4H4v16h6 M9 12h12l-4-4 M21 12l-4 4",
  check:"M4 13l5 5L20 6", plus:"M12 4v16M4 12h16", arrow:"M5 12h14l-5-5 M19 12l-5 5",
  hold:"M8 5v14 M16 5v14", guide:"M4 4h7l2 2h7v11h-7l-2-2H4 M4 4v18",
  receipt:"M4 4l15 15 M8 19h11V8", sale:"M4 19L19 4 M8 4h11v11", return:"M20 18v-4a6 6 0 0 0-6-6H4l5-5 M4 8l5 5",
  opening:"M12 4v16 M4 12h16"
};
export function icon(key) {
  const ns="http://www.w3.org/2000/svg";
  const svg=document.createElementNS(ns,"svg"), path=document.createElementNS(ns,"path");
  svg.setAttribute("viewBox","0 0 24 24");
  svg.setAttribute("aria-hidden","true");
  path.setAttribute("d",paths[key]);
  svg.append(path);
  return svg;
}
