// Run via python -m integration.browser. Only drive the freshly spawned test browser.
import {spawn} from "node:child_process";
import {mkdirSync, readFileSync, writeFileSync} from "node:fs";
import {join} from "node:path";
import {setTimeout as delay} from "node:timers/promises";
import assert from "node:assert/strict";

const [chrome, profile, origin, role, mode] = process.argv.slice(2);
const code = readFileSync(0,"utf8");
const browser = spawn(chrome,["--headless=new","--disable-background-networking","--disable-component-update",
  "--no-first-run","--no-default-browser-check","--disable-sync","--disable-extensions",
  "--user-data-dir="+profile,"--remote-debugging-port=0","about:blank"],{stdio:"ignore",windowsHide:true});
const errors = [];
const directory="artifacts/browser/"+(chrome.toLowerCase().includes("msedge")?"edge":"chrome");
let requests=0;
const populated=mode==="populated";
let socket, seq=0;
const callbacks=new Map();
async function wait(probe,label) {
  for(let i=0;i<120;i++){
    if(await probe()) return;
    await delay(75);
  }
  throw Error("Timed out waiting for "+label);
}
async function start() {
  let port;
  await wait(()=>{
    try { port=readFileSync(join(profile,"DevToolsActivePort"),"utf8").split("\n")[0].trim(); }
    catch {return false;}
    return /^\d+$/.test(port);
  },"temporary browser");
  const tabs=await (await fetch("http://127.0.0.1:"+port+"/json/list")).json();
  socket=new WebSocket(tabs.find(t=>t.type==="page").webSocketDebuggerUrl);
  socket.onmessage=({data})=>{
    const {id,method,params,result,error}=JSON.parse(data);
    if (method==="Network.requestWillBeSent" && params.request.url.startsWith(origin+"/api/")) requests++;
    if (id) return callbacks.get(id)?.(result,error);
    if (method==="Runtime.exceptionThrown") errors.push("Page exception");
    if (method==="Runtime.consoleAPICalled" && params.type==="error") errors.push("Console error");
    if (method==="Network.responseReceived" && params.response.status>=400) errors.push(params.response.status+" "+new URL(params.response.url).pathname);
    if (method==="Network.loadingFailed" && !params.canceled) errors.push(params.errorText);
    if (method==="Log.entryAdded" && params.entry.level==="error") errors.push(params.entry.source+" error");
  };
  await new Promise(resolve=>socket.onopen=resolve);
  for(const name of ["Page","Runtime","Network","Log"]) await call(name+".enable");
}
function call(method,params={}) {
  return new Promise((resolve,reject)=>{
    const id=++seq;
    callbacks.set(id,(result,error)=>{
      callbacks.delete(id);
      if(error) reject(Error(error.message)); else resolve(result);
    });
    socket.send(JSON.stringify({id,method,params}));
  });
}
async function evaluate(expression) {
  const result=await call("Runtime.evaluate",{expression,returnByValue:true});
  if(result.exceptionDetails) throw Error("Page script failed");
  return result.result.value;
}
const visible = text=>wait(()=>evaluate("document.body?.innerText.includes("+JSON.stringify(text)+")"),text);
async function click(text) {
  const find="Array.from(document.querySelectorAll('button')).find(b=>b.textContent.trim()==="+JSON.stringify(text)+" && b.offsetWidth && !b.disabled)";
  await wait(()=>evaluate("Boolean("+find+")"),text);
  const {x,y}=await evaluate("(()=>{const b="+find+";b.scrollIntoView({block:'center'});const r=b.getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2};})()");
  for(const type of ["mousePressed","mouseReleased"]) await call("Input.dispatchMouseEvent",{x,y,type,button:"left",clickCount:1});
}
const size=(width,height)=>call("Emulation.setDeviceMetricsOverride",{width,height,deviceScaleFactor:1,mobile:width<600});
async function capture(name) {
  await evaluate("window.scrollTo(0,0)");
  await delay(200);
  assert.equal(await evaluate("document.documentElement.scrollWidth<=innerWidth"),true,name+" overflow");
  const {data}=await call("Page.captureScreenshot",{captureBeyondViewport:true,
    clip:{x:0,y:0,width:await evaluate("innerWidth"),height:await evaluate("document.documentElement.scrollHeight"),scale:1}});
  writeFileSync(directory+"/"+mode+"-"+name+".png",Buffer.from(data,"base64"));
  console.log("Captured",name);
}
async function post(sample,kind,outcome) {
  if(sample) await click("Load "+sample);
  await click("Review "+kind);
  await visible("Confirm posting");
  assert.ok(!/false|undefined|null/.test(await evaluate("document.querySelector('dialog').innerText")),"Stray value in review");
  await click("Confirm posting");
  await visible(outcome);
  await wait(()=>evaluate("!!document.querySelector('main section') && !document.body.innerText.includes('Loading current')"),"projections");
  console.log(outcome);
}

async function key(key) {
  for(const type of ["keyDown","keyUp"])
    await call("Input.dispatchKeyEvent",{type,key,code:key,windowsVirtualKeyCode:key==="Enter"?13:27,
      text:key==="Enter" && type==="keyDown"?"\r":""});
}
async function widths() {
  // Reflow equivalents of a 1440px desktop at 125%, 150% and 200%.
  for(const width of [320,360,390,768,1024,1152,960,720,1440]) {
    await size(width,900);
    await delay(60);
    assert.ok(await evaluate("document.documentElement.scrollWidth<=innerWidth"),"overflow at "+width);
    if(width<=390) assert.ok(await evaluate("Array.from(document.querySelectorAll('.scroll')).every(r=>r.scrollWidth<=r.clientWidth)"),"row overflow at "+width);
  }
}

async function checkReceiptForm() {
  // Exercise the real form with synthetic reconciliation rows without posting to the ledger.
  const result=await call("Runtime.evaluate",{awaitPromise:true,returnByValue:true,expression:`
    (async()=>{
      const {receivingForm}=await import("/forms.mjs");
      const {details}=await import("/state.mjs");
      const lines=[
        {line_no:1,sku:"water",outstanding:"0"},
        {line_no:2,sku:"juice",outstanding:"50"},
        {line_no:3,sku:"soap",outstanding:"0"},
        {line_no:7,sku:"rice",outstanding:"20"}
      ];
      const api={get:async()=>({invoice_ref:"A",closed:false,lines}),
        all:async path=>[{pack:"carton",factor:path.includes("/juice/")?12:6}]};
      const data=await details(api,{invoices:[{invoice_ref:"A"}],warehouses:[{warehouse:"A",name:"Central"}],
        products:lines.map(l=>({sku:l.sku,base_unit:l.sku==="rice"?"bag":"bottle"}))},{view:"receiving",ref:"A"});
      let posted;
      const form=receivingForm({data,product:s=>s,confirm:op=>posted=op.body.lines[0]}).querySelector("form");
      const {line,packs,ref}=form.elements;
      ref.value="GR";
      packs.value="2";
      packs.dispatchEvent(new Event("input",{bubbles:true}));
      const initial=[line.value,form.querySelector("output").textContent];
      if(line.value!=="2") return initial;
      line.value="7";
      line.dispatchEvent(new Event("change",{bubbles:true}));
      form.dispatchEvent(new Event("submit",{cancelable:true}));
      return [...initial,form.querySelector("output").textContent,posted];
    })()`});
  assert.ok(!result.exceptionDetails,"Receipt form failed to render or submit");
  const [line,initial,changed,posted]=result.result.value;
  assert.equal(line,"2");
  assert.match(initial,/24 physical bottles/);
  assert.match(changed,/12 physical bags/);
  assert.deepEqual(posted,{invoice_line_no:7,sku:"rice",pack:"carton",factor:6,packs:2,damaged:"0"});
}

async function explore() {
  await visible("Populated demo");
  await visible("PKR 4,128.00");
  assert.deepEqual(await evaluate("Array.from(document.querySelectorAll('.metric strong'),s=>s.textContent)"),["9,124","15","9,139"]);
  assert.equal(requests,4);
  await capture("overview");
  await widths();
  for(const [screen,marker,name] of [
    ["Inventory","Warehouse balances","inventory"],
    ["Stock movements","219 matching movements","ledger"],
    ["Supplier reconciliation","Supplier discrepancies","reconciliation"],
    ["Purchasing","Invoice register","purchasing"],
    ["Sales","Sale register","sales"],
    ["Customer returns","Returnable quantity","inspection"],
    ["Receiving","Select invoice","receiving"]
  ]) {
    requests=0;
    const begin=performance.now();
    await click(screen);
    await visible(marker);
    console.log(screen,requests,"requests",Math.round(performance.now()-begin),"ms");
    if(name==="ledger") {
      assert.equal(await evaluate("document.querySelectorAll('tbody tr').length"),25);
      await click("Show more movements · 25 of 219");
      assert.equal(await evaluate("document.querySelectorAll('tbody tr').length"),50);
    }
    if(name==="receiving") {
      assert.equal(await evaluate("document.querySelector('[name=invoice_ref]').value"),"PO-A-S2");
      await visible("Packs delivered");
      await evaluate(`{const input=document.querySelector('[name=packs]');input.value="2";input.dispatchEvent(new Event("input",{bubbles:true}));}`);
      await visible("2 cartons × 24 bars");
      await visible("48 expected sellable");
      await evaluate(`{const select=document.querySelector('[name=pack]');select.value="1";select.dispatchEvent(new Event("change",{bubbles:true}));}`);
      await visible("2 expected sellable");
      await evaluate(`{const select=document.querySelector('[name=line]');select.value="2";select.dispatchEvent(new Event("change",{bubbles:true}));}`);
      await visible("Only 0 bottles outstanding");
      await evaluate(`{const input=document.querySelector('[name=line]');input.value="1";input.dispatchEvent(new Event("change",{bubbles:true}));}`);
      await visible("48 expected sellable");
    }
    if(name!=="ledger") await capture(name);
    await widths();
  }
}

async function checkCodeEntry() {
  await visible("Demo code");
  const input="document.querySelector('input[type=password]')";
  assert.ok(await evaluate(`(()=>{
    const clipboardData=new DataTransfer();
    clipboardData.setData("text/plain","a".repeat(8)+"\\n");
    return !${input}.dispatchEvent(new ClipboardEvent("paste",{clipboardData,cancelable:true}));
  })()`),"Reject pasted line breaks before the password field can drop them");
  for(const text of ["a".repeat(65),"a".repeat(7)," aaaaaaaa","aaaaaaaa ","a bbbbbb","é".repeat(8),"📦".repeat(33)]) {
    await call("Input.insertText",{text});
    assert.ok(await evaluate(input+".value.length==="+text.length),"Input truncated");
    await click("Open workspace");
    await visible("ASCII");
    await evaluate(input+".value='';"+input+".focus()");
  }
}

async function login() {
  await visible("Demo code");
  await call("Input.insertText",{text:code});
  await click("Open workspace");
}
async function observer() {
  await visible(populated?"4,446":"928");
  await capture("observer");
  assert.deepEqual(await evaluate("Array.from(document.querySelectorAll('nav button'),b=>b.textContent)"),
    ["Overview","Inventory","Stock movements"]);
  assert.ok(!await evaluate("document.body.innerText.includes('PKR')"));
  await click("Stock movements");
  await visible("Stock ledger");
  assert.equal(await evaluate("document.querySelectorAll('tbody button').length"),0);
  assert.equal(await evaluate("document.querySelector('[name=warehouse]').options.length"),2);
  console.log("Observer limited to Karachi stock, no financial views or document links");
}
async function manager() {
  await visible("No invoices");
  await checkReceiptForm();
  await visible("Guided demo");
  await click("Purchasing");
  await post("sample invoice","invoice","PKR 600,000.00");
  await click("Open receiving");
  // Drop one acknowledgement after the server has committed the real receipt.
  // Reload ends this test shim and the in-memory session. Only the journal survives.
  await evaluate(`{
    const send = window.fetch;
    window.fetch = async (...args) => {
      const response = await send(...args);
      if (args[0].endsWith("/receipts") && response.status === 201) {
        window.fetch = send;
        throw new Error("Synthetic lost acknowledgement");
      }
      return response;
    };
  }`);
  await click("Load first delivery");
  await visible("720 physical");
  await visible("708 expected sellable");
  await evaluate(`{const input=document.querySelector('[name=damaged]');input.value="721";input.dispatchEvent(new Event("input",{bubbles:true}));}`);
  await visible("Damage cannot exceed 720");
  await click("Review receipt");
  assert.ok(await evaluate("!document.querySelector('dialog').open"));
  await click("Load first delivery");
  await visible("708 expected sellable");
  await capture("receipt-preview");
  await click("Review receipt");
  await visible("Confirm posting");
  await key("Escape");
  await wait(()=>evaluate("document.activeElement.textContent==='Review receipt'"),"restored focus");
  await click("Review receipt");
  await click("Confirm posting");
  await visible("Posting result unconfirmed");
  await visible("480");
  await call("Page.reload");
  await login();
  await click("Review retry");
  await visible("Check your last entry");
  // The operator sees the business document, never the wire request or its key.
  const dialog=await evaluate("document.querySelector('dialog').innerText");
  for(const text of ["GR-1","INV-PK-001","Karachi Central","60 × carton (12) = 720 units · 12 damaged","may already have been saved"])
    assert.ok(dialog.includes(text),"Recovery summary lacks "+text);
  const stored=await evaluate("sessionStorage.getItem(sessionStorage.key(0))");
  assert.equal(await evaluate("sessionStorage.length"),1);
  assert.ok(!dialog.includes(JSON.parse(stored).key) && !/[{}]|purchase-invoices/.test(dialog),"Raw request exposed");
  for(const width of [320,390,1440]) {
    await size(width,900);
    await delay(60);
    assert.ok(await evaluate("(()=>{const d=document.querySelector('dialog');return d.scrollWidth<=d.clientWidth && document.documentElement.scrollWidth<=innerWidth;})()"),"dialog overflow at "+width);
    await capture("recovery-"+width);
  }
  await size(1440,1000);
  await key("Escape");
  await visible("Posting result unconfirmed");
  assert.equal(await evaluate("sessionStorage.getItem(sessionStorage.key(0))"),stored,"Cancel must keep the original request");
  // A refused retry proves nothing about the original. Keep the same request and key.
  await evaluate(`{
    const original=window.fetch;
    window.fetch=async (...args)=>{
      if (!args[0].endsWith("/receipts")) return original(...args);
      window.fetch=original;
      window.refusedKey=args[1].headers["Idempotency-Key"];
      return Response.json({error:{code:"FORBIDDEN"}},{status:403});
    };
  }`);
  await click("Review retry");
  await click("Retry original");
  await wait(()=>evaluate("!!window.refusedKey && !document.querySelector('dialog').open"),"refused retry");
  await visible("Posting result unconfirmed");
  assert.equal(await evaluate("refusedKey"),JSON.parse(stored).key);
  assert.equal(await evaluate("sessionStorage.getItem(sessionStorage.key(0))"),stored,"Refusal must keep the original request");
  await click("Review retry");
  await click("Retry original");
  await visible("708 sellable");
  await visible("480");
  assert.equal(await evaluate("sessionStorage.length"),0);
  console.log("Recovered GR-1 after lost response and reload");
  await capture("receiving");
  await post("second delivery","receipt","452 sellable");
  await click("Close delivery");
  await click("Confirm posting");
  await visible("PKR 20,000.00");
  await visible("Confirmed shortage · 24 units");
  await capture("supplier");
  await click("Sales");
  await post("sample sale","sale","PKR 144,000.00");
  await capture("sales");
  await click("Inspect a return");
  await click("Load sample return");
  await evaluate("document.querySelector('[name=returned]').value='241'");
  await click("Review return");
  await visible("Check the remaining eligible units");
  await post("sample return","return","8 restocked");
  await visible("230");
  await capture("returns");
  await click("Inventory");
  await visible("928");
  await click("Stock movements");
  await visible("Stock ledger");
  assert.equal(await evaluate("document.querySelectorAll('tbody tr').length"),4);
  await evaluate(`{
    const original=window.fetch;
    window.fetch=async (...args)=>{
      if (!args[0].endsWith("/returns/RT-1")) return original(...args);
      window.fetch=original;
      const result=await original(...args);
      await new Promise(resolve=>window.resumeDocument=resolve);
      return result;
    };
  }`);
  await click("RT-1");
  await wait(()=>evaluate("!!window.resumeDocument"),"delayed source");
  await key("Escape");
  await click("Walkthrough");
  await evaluate("resumeDocument()");
  await delay(120);
  assert.equal(await evaluate("document.querySelector('dialog h2').textContent"),"Five-minute walkthrough");
  await click("Close");
  await click("RT-1");
  await visible("Customer damage");
  await click("Close");
  await evaluate("document.querySelector('[name=kind]').value='receipt'");
  await click("Apply filters");
  await wait(()=>evaluate("document.querySelectorAll('tbody tr').length===2"),"receipt filter");
  await click("Overview");
  await visible("PKR 20,000.00");
  assert.deepEqual(await evaluate("Array.from(document.querySelectorAll('.metric strong'),s=>s.textContent)"),["928","18","946"]);
  await visible("Supplier deliveries 16");
  await visible("Customer returns 2");
  await visible("PKR 8,000.00");
  await visible("PKR 12,000.00");
  await visible("Asia/Karachi");
  await visible("GMT+5");
  await capture("overview");
  await widths();
  await evaluate(`{
    const original=window.fetch;
    window.fetch=async (...args)=>{
      if(args[0].endsWith("/overview")) {
        window.fetch=original;
        throw new Error("Synthetic overview interruption");
      }
      return original(...args);
    };
  }`);
  await click("Refresh");
  await visible("Current figures unavailable");
  assert.equal(await evaluate("document.querySelectorAll('.metric').length"),0);
  await click("Retry");
  await visible("PKR 20,000.00");
  // Stress rendering separately from the authoritative guided assertions.
  await evaluate(`{
    const original=window.fetch;
    window.fetch=async (...args)=>{
      const response=await original(...args);
      if (args[0].endsWith("/overview")) {
        const totals=await response.json();
        totals.exposure.USD=totals.damage_value.USD="922337202826484029566279717351587.8201";
        totals.shortage_value.USD="0.0000";
        return Response.json(totals);
      }
      if(args[0].endsWith("/recent-movements")) {
        const rows=await response.json();
        rows[0].source_ref="X".repeat(80);
        rows[0].sellable_delta="-9007199254740993";
        rows[0].held_delta="9007199254740993";
        return Response.json(rows);
      }
      return response;
    };
    window.restoreFetch=()=>{window.fetch=original;};
  }`);
  await click("Refresh");
  await visible("USD 922,337,202,826,484,029,566,279,717,351,587.8201");
  await visible("PKR 20,000.00");
  await visible("X".repeat(80));
  await visible("-9,007,199,254,740,993");
  await visible("+9,007,199,254,740,993");
  await widths();
  await evaluate("restoreFetch()");
  await click("Refresh");
  await visible("Customer returns 2");
  await size(1024,768);
  await capture("laptop");
  await size(768,1024);
  await capture("tablet");
  await size(390,844);
  await capture("mobile");
  assert.ok(await evaluate("Array.from(document.querySelectorAll('.scroll')).every(r=>r.scrollWidth<=r.clientWidth)"));
  await evaluate("document.querySelector('summary').focus()");
  await key("Enter");
  await wait(()=>evaluate("!!document.querySelector('details[open]')"),"UTC audit");
  assert.ok(await evaluate("document.querySelector('details[open] small').innerText.includes(document.querySelector('time').dateTime)"));
  await capture("movement-details");
  await click("Menu");
  await key("Escape");
  assert.equal(await evaluate("document.activeElement.textContent"),"Menu");
  await click("Menu");
  await click("Customer returns");
  await visible("Returnable quantity");
  await capture("inspection-mobile");
  await click("Sign out");
  await visible("Demo code");
  assert.ok(await evaluate("!document.querySelector('main') && !document.querySelector('dialog').textContent"));
  await evaluate(`{
    const original=window.fetch;
    window.fetch=async (...args)=>{
      const response=await original(...args);
      if (args[0]!=="/session") return response;
      window.fetch=original;
      const session=await response.json();
      session.expires=Date.now()/1000+1;
      return Response.json(session);
    };
  }`);
  await login();
  await visible("Session expired");
  assert.equal(await evaluate("document.querySelectorAll('main').length"),0);
}

try {
  mkdirSync(directory,{recursive:true});
  await start();
  await size(1440,1000);
  await call("Page.navigate",{url:origin+"/"});
  if(role==="manager" && !populated) await checkCodeEntry();
  await login();
  if (role==="observer") await observer();
  else if(populated) await explore();
  else await manager();
  assert.deepEqual(errors,[]);
  console.log(role,"complete, no page errors or failed requests");
} catch (error) {
  if(socket?.readyState===1) {
    console.log(errors);
    if(await evaluate("!!document.querySelector('main')")) await capture("diagnostic");
  }
  throw error;
} finally {
  if(socket?.readyState===1) socket.send(JSON.stringify({id:++seq,method:"Browser.close"}));
  for(let i=0;i<40 && browser.exitCode===null;i++) await delay(100);
  if(browser.exitCode===null) browser.kill();
  socket?.close();
}
