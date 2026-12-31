// Run via python -m integration.container IMAGE browser. Drives only the browser it starts.
import {spawn} from "node:child_process";
import {mkdirSync, readFileSync, writeFileSync} from "node:fs";
import {join} from "node:path";
import {setTimeout as delay} from "node:timers/promises";
import assert from "node:assert/strict";

const [chrome, profile, origin, port443] = process.argv.slice(2);
const directory = "artifacts/"+(port443?"branded/":"hosted/")+(chrome.toLowerCase().includes("msedge")?"edge":"chrome");
mkdirSync(directory,{recursive:true});
const browser = spawn(chrome,["--headless=new","--disable-background-networking","--disable-component-update",
  "--no-first-run","--no-default-browser-check","--disable-sync","--disable-extensions",
  // Real name, real secure cookies, but every connection stays on this machine.
  ...(port443?["--ignore-certificate-errors","--host-resolver-rules=MAP "+new URL(origin).hostname+":443 127.0.0.1:"+port443+",MAP * ~NOTFOUND,EXCLUDE 127.0.0.1"]:[]),
  "--user-data-dir="+profile,"--remote-debugging-port=0","about:blank"],{stdio:"ignore",windowsHide:true});

async function wait(probe, label, seconds=12) {
  const limit = Date.now()+seconds*1000;
  while (Date.now()<limit) {
    if (await probe()) return;
    await delay(60);
  }
  throw Error("Timed out waiting for "+label);
}
function connect(url) {
  const socket = new WebSocket(url), callbacks = new Map(), listeners = [];
  let seq = 0;
  socket.onmessage = ({data}) => {
    const {id,method,params,result,error} = JSON.parse(data);
    if (id) { callbacks.get(id)(result,error); callbacks.delete(id); }
    else for (const listen of listeners) listen(method,params);
  };
  return new Promise(resolve=>socket.onopen=()=>resolve({listeners,
    call:(method,params={})=>new Promise((done,fail)=>{
      callbacks.set(++seq,(result,error)=>error?fail(Error(method+": "+error.message)):done(result));
      socket.send(JSON.stringify({id:seq,method,params}));
    })}));
}

class Page {
  constructor(link) {
    this.call = link.call;
    this.problems = [];
    link.listeners.push((method,params)=>{
      if (method==="Network.requestWillBeSent") {
        const url = new URL(params.request.url);
        if (url.protocol.startsWith("http") && url.origin!==origin) this.problems.push("left the visitor's address for "+url.host);
      }
      if (method==="Runtime.exceptionThrown") this.problems.push("exception "+params.exceptionDetails.exception?.description);
      if (method==="Network.responseReceived" && params.response.status>=400)
        this.problems.push(params.response.status+" "+new URL(params.response.url).pathname.split("/").at(-1));
      if (method==="Log.entryAdded" && params.entry.source==="security") this.problems.push(params.entry.text);
    });
  }
  static async open(path, context) {
    const {targetId} = await root.call("Target.createTarget",{url:"about:blank",browserContextId:context});
    const page = new Page(await connect("ws://127.0.0.1:"+port+"/devtools/page/"+targetId));
    for (const name of ["Page","Runtime","Network","Log"]) await page.call(name+".enable");
    await page.size(1440,1000);
    await page.call("Page.navigate",{url:origin+path});
    return page;
  }
  size(width,height) { return this.call("Emulation.setDeviceMetricsOverride",{width,height,deviceScaleFactor:1,mobile:width<600}); }
  async run(expression) {
    const {result,exceptionDetails} = await this.call("Runtime.evaluate",{expression,returnByValue:true,awaitPromise:true});
    if (exceptionDetails) throw Error("Page script failed: "+expression.slice(0,80));
    return result.value;
  }
  sees(text, seconds) {
    return wait(()=>this.run("Boolean(document.body?.innerText.includes("+JSON.stringify(text)+"))").catch(()=>false),text,seconds);
  }
  async press(text, scope="document") {
    const find = "[..."+scope+".querySelectorAll('button,a')].find(b=>b.textContent.trim()==="+JSON.stringify(text)+" && b.offsetWidth && !b.disabled)";
    await wait(()=>this.run("Boolean("+find+")").catch(()=>false),"control "+text);
    // Real pointer input also proves that nothing covers the control. A wrapped link has a box per line.
    const {x,y} = await this.run("(()=>{const b="+find+";b.scrollIntoView({block:'center',behavior:'instant'});const r=b.getClientRects()[0];return {x:r.x+r.width/2,y:r.y+r.height/2};})()");
    for (const type of ["mousePressed","mouseReleased"]) await this.call("Input.dispatchMouseEvent",{x,y,type,button:"left",clickCount:1});
  }
  async fits(label) {
    for (const width of [320,390,768,1024,1440]) {
      await this.size(width,900);
      await delay(50);
      assert.ok(await this.run("document.documentElement.scrollWidth<=innerWidth"),label+" overflows at "+width);
    }
    await this.size(1440,1000);
  }
  async capture(name, width=1440) {
    // Hidden tabs are not painted, so a screenshot of one can wait for minutes.
    await this.call("Page.bringToFront");
    await this.size(width,width<600?844:1000);
    await this.run("[...document.images].forEach(i=>i.loading='eager');scrollTo(0,0)");
    await wait(()=>this.run("[...document.images].every(i=>i.complete && i.naturalWidth)"),"images");
    await delay(150);
    const height = await this.run("document.documentElement.scrollHeight");
    const {data} = await this.call("Page.captureScreenshot",{captureBeyondViewport:true,clip:{x:0,y:0,width,height,scale:1}});
    writeFileSync(directory+"/"+name+".png",Buffer.from(data,"base64"));
    await this.size(1440,1000);
  }
  async record(sample, kind, outcome) {
    if (sample) await this.press("Load "+sample);
    await this.press("Review "+kind);
    await this.press("Confirm posting");
    await this.sees(outcome);
  }
  metrics() { return this.run("[...document.querySelectorAll('.metric strong')].map(s=>s.textContent)"); }
}

let root, port;
async function visitor() { return (await root.call("Target.createBrowserContext")).browserContextId; }

async function guided(context) {
  const page = await Page.open("/",context);
  await page.sees("Know what arrived");
  await page.fits("landing");
  await page.capture("landing");
  await page.capture("landing-mobile",390);
  for (const id of ["choices","delivery","engineering"]) assert.ok(await page.run("!!document.getElementById('"+id+"')"));
  const links = await page.run("[...document.querySelectorAll('.links a')].map(a=>a.href)");
  assert.equal(links.length,4);
  assert.ok(links.every(link=>link.startsWith("https://github.com/mubashar-ds/distrisuite")));
  const words = await page.run("document.body.innerText");
  assert.doesNotMatch(words,/terminal|localhost|temporary code|docker|local server/i);

  await page.press("Start Guided Walkthrough");
  await page.sees("Preparing your workspace");
  await page.capture("preparing-mobile",390);
  await page.sees("Step 1 of 6",60);
  assert.equal(await page.run("document.cookie"),"","The session must stay hidden from scripts");
  await page.fits("guided overview");
  await page.capture("guided-start");
  await page.press("Go to Purchasing");
  await page.record("sample invoice","invoice","PKR 600,000.00");
  await page.sees("Step 2 of 6");
  await page.press("Go to Receiving");
  // The server commits this receipt, then the browser loses the reply and reloads.
  await page.run(`{const send=window.fetch;window.fetch=async(...args)=>{const response=await send(...args);
    if(args[0].endsWith("/receipts") && response.status===201){window.fetch=send;throw Error("lost");}return response;};}0`);
  await page.record("first delivery","receipt","Posting result unconfirmed");
  await page.call("Page.reload");
  await page.sees("Posting result unconfirmed");
  await page.press("Review retry");
  await page.press("Retry original");
  await page.sees("708 sellable");
  await page.sees("Step 3 of 6");
  await page.capture("guided-receiving");
  await page.record("second delivery","receipt","452 sellable");
  await page.sees("Step 4 of 6");
  await page.press("Close delivery");
  await page.press("Confirm posting");
  await page.sees("PKR 20,000.00");
  await page.press("Go to Sales");
  await page.record("sample sale","sale","PKR 144,000.00");
  await page.press("Go to Customer returns");
  await page.record("sample return","return","8 restocked");
  await page.sees("928 sellable + 18 held = 946 on site");
  await page.press("Overview");
  await wait(async()=>(await page.metrics()).join()==="928,18,946","final figures");
  await page.sees("PKR 20,000.00");
  await page.sees("Walkthrough complete");
  await page.fits("guided complete");
  await page.capture("guided-complete");
  await page.capture("guided-complete-mobile",390);
  await page.press("Review the supplier amount");
  await page.sees("Supplier discrepancies");
  await page.capture("guided-supplier");
  await page.press("Trace the stock movements");
  await page.sees("4 matching movements");
  console.log("Guided journey recovered a lost reply and finished at 928 + 18 = 946");
  return page;
}

async function interactive(context) {
  const page = await Page.open("/",context);
  await page.press("Try Interactive Demo");
  await page.sees("PKR 4,128.00",60);
  assert.deepEqual(await page.metrics(),["9,124","15","9,139"]);
  await page.fits("interactive overview");
  await page.capture("interactive-overview");
  await page.capture("interactive-overview-mobile",390);
  for (const [screen,marker] of [["Purchasing","Invoice register"],["Receiving","Select invoice"],["Inventory","Warehouse balances"],
    ["Supplier reconciliation","Supplier discrepancies"],["Customer returns","Returnable quantity"],["Stock movements","219 matching movements"],["Sales","Sale register"]]) {
    await page.press(screen);
    await page.sees(marker);
    await page.fits(screen);
  }
  await page.run(`{const f=document.querySelector("form").elements;f.ref.value="SO-OWN";f.packs.value="1";f.price.value="65";
    f.packs.dispatchEvent(new Event("input",{bubbles:true}));}0`);
  await page.record(null,"sale","SO-OWN dispatched");
  await page.press("Overview");
  await wait(async()=>(await page.metrics())[0]==="9,112","own sale");
  console.log("Interactive workspace opened with its dataset and recorded a separate sale");
  return page;
}

try {
  await wait(()=>{
    try { port = readFileSync(join(profile,"DevToolsActivePort"),"utf8").split("\n")[0].trim(); } catch { return false; }
    return /^\d+$/.test(port);
  },"browser");
  root = await connect((await (await fetch("http://127.0.0.1:"+port+"/json/version")).json()).webSocketDebuggerUrl);
  const [first,second,third] = [await visitor(),await visitor(),await visitor()];
  const [one,two] = await Promise.all([guided(first),interactive(second)]);

  const full = await Page.open("/",third);
  await full.sees("All demonstration workspaces are in use");
  await full.press("Try Interactive Demo");
  await delay(400);
  await full.sees("All demonstration workspaces are in use");
  await full.capture("capacity-reached");
  await full.press("Open the sample report");
  // The landing page mentions the report too, so wait for the address as well.
  await wait(()=>full.run("location.href").then(href=>href===origin+"/example",()=>false),"sample report");
  await full.sees("INV-104");
  await full.fits("sample report");
  assert.deepEqual(full.problems,["503 session"]);
  console.log("Capacity message offers the sample report");

  const tab = await Page.open("/demo",first);
  await tab.sees("Walkthrough complete");
  await tab.press("Overview");
  await wait(async()=>(await tab.metrics()).join()==="928,18,946","shared figures");
  const again = await Page.open("/",first);
  await again.sees("Return to your workspace");
  await again.press("Try Interactive Demo");
  await again.sees("Replace your open workspace?");
  await again.press("Cancel");

  // Two tabs hold the same workspace while a third replaces it.
  await one.press("Sales");
  await one.sees("Sale register");
  await one.press("Load sample sale");
  await one.press("Review sale");
  await again.press("Try Interactive Demo");
  await again.press("Close it and start new");
  await again.sees("PKR 4,128.00",60);
  await one.press("Confirm posting");
  await one.sees("This workspace is no longer available");
  assert.equal(await one.run("document.querySelector('#review').open"),false);
  assert.equal(await one.run("Object.keys(sessionStorage).filter(k=>k.startsWith('distri.')).length"),0);
  await one.capture("workspace-replaced");
  await tab.press("End demonstration");
  await tab.sees("Another tab has opened a newer workspace");
  await again.press("Refresh");
  await wait(async()=>(await again.metrics()).join()==="9,124,15,9,139","untouched replacement");
  await one.press("Open the current workspace");
  await one.sees("PKR 4,128.00");
  await tab.press("Open the current workspace");
  await tab.sees("PKR 4,128.00");

  // A confirmation given for a workspace that has since been replaced needs a new answer.
  const [late,quick] = [await Page.open("/",first),await Page.open("/",first)];
  for (const page of [late,quick]) {
    await page.press("Start Guided Walkthrough");
    await page.sees("Replace your open workspace?");
  }
  await quick.press("Close it and start new");
  await quick.sees("Step 1 of 6",60);
  await late.press("Close it and start new");
  await late.sees("This workspace was opened in another tab after your last choice.");
  await late.press("Cancel");
  await quick.press("Refresh");
  await quick.sees("Step 1 of 6");
  console.log("Stale tabs could not post to, end or replace a newer workspace");

  // Every tab follows the workspace that is open now. Ending it there ends it everywhere.
  await tab.press("Overview");
  await tab.press("Open the current workspace");
  await tab.sees("Step 1 of 6");
  await one.press("Overview");
  await one.press("Open the current workspace");
  await one.sees("Step 1 of 6");
  // The closing request never arrives. Nothing may claim that the workspace has gone.
  const lose = `{const send=window.fetch;window.fetch=async(...args)=>{if(args[0]==="/visitor/end"){window.fetch=send;throw Error("lost");}return send(...args);};}0`;
  await tab.run(lose);
  await tab.press("End demonstration");
  await tab.sees("Closing was not confirmed");
  await tab.fits("closing not confirmed");
  await tab.capture("closing-unconfirmed");
  const reminder = "JSON.parse(localStorage.getItem('distri.open'))?.run";
  assert.equal(await tab.run(reminder),await quick.run("fetch('/visitor/session').then(r=>r.json()).then(s=>s.run)"));
  await tab.press("Return to my workspace");
  await tab.sees("Step 1 of 6");
  await tab.run(lose);
  await tab.press("End demonstration");
  await tab.press("Try closing again");
  await tab.sees("Know what arrived");
  console.log("An unconfirmed closure offered a return and a safe retry");
  await one.press("Inventory");
  await one.sees("This workspace is no longer available");
  await one.sees("Your workspace has been closed.");
  await one.capture("workspace-ended");

  // A finished visit leaves nothing to explain, even once the service has forgotten it.
  // Wait for its slot, because a capacity notice would be correct until then.
  await wait(()=>two.run("fetch('/visitor/session',{credentials:'omit'}).then(r=>r.json()).then(s=>s.available)"),"released slot",30);
  const back = await Page.open("/",first);
  await delay(500);
  assert.equal(await back.run("document.querySelector('#notice').hidden"),true);
  assert.equal(await back.run("localStorage.getItem('distri.open')"),null);
  // An old cookie alone says nothing. An unfinished visit is explained once.
  const old = await Page.open("/example",await visitor()), secure = origin.startsWith("https:");
  await old.call("Network.setCookie",{url:origin,name:secure?"__Host-distri":"distri",value:"x".repeat(43),path:"/",secure,httpOnly:true,sameSite:"Strict"});
  const notice = async()=>{ await old.call("Page.navigate",{url:origin+"/"}); await old.sees("Know what arrived"); await delay(700); return old.run("document.querySelector('#notice').innerText"); };
  assert.equal(await notice(),"");
  assert.equal(await old.run("fetch('/visitor/session').then(r=>r.json()).then(s=>s.reason)"),"lost");
  await old.run("localStorage.setItem('distri.open',JSON.stringify({run:'x',until:Math.ceil(Date.now()/1000)+600}))");
  assert.match(await notice(),/^Your earlier workspace has closed\./);
  assert.equal(await notice(),"");
  // The service still knows this reason, and repeats it on every request.
  await old.call("Page.addScriptToEvaluateOnNewDocument",{source:`const send=window.fetch;window.fetch=(url,...rest)=>
    url==="/visitor/session"?Promise.resolve(Response.json({state:"ended",reason:"idle",available:true})):send(url,...rest);`});
  assert.equal(await notice(),"");
  await old.run("localStorage.setItem('distri.open',JSON.stringify({run:'x',until:1}))");
  assert.match(await notice(),/^Your workspace closed after a period without activity\./);
  assert.equal(await notice(),"");
  assert.deepEqual(old.problems,[]);
  console.log("An earlier workspace is mentioned only after an unfinished visit");
  assert.equal(await two.run("fetch('/visitor/session').then(r=>r.json()).then(s=>s.state)"),"ready");
  assert.deepEqual([two.problems,quick.problems],[[],["409 session"]]);
  assert.deepEqual([again.problems,late.problems],[["409 session","409 session"],["409 session","409 session"]]);
  assert.deepEqual(tab.problems.filter(p=>!p.startsWith("401 ")),["409 end"]);
  assert.ok(one.problems.length && one.problems.every(p=>p.startsWith("401 ")),one.problems.join());
  console.log("Second tab shared the workspace. Closing it ended both tabs and left the other visitor alone");
} finally {
  if (root) await root.call("Browser.close").catch(()=>{});
  for (let i=0;i<40 && browser.exitCode===null;i++) await delay(100);
  if (browser.exitCode===null) browser.kill();
}
process.exit(0);
