import test from "node:test";
import assert from "node:assert/strict";
import { steps, position, facts } from "../web/hosted/tour.mjs";
import { readFileSync, readdirSync } from "node:fs";
import { startMessage, endedMessage, start, end, live } from "../web/hosted/visitor.mjs";
import { connect, journalSlot } from "../web/operations/api.mjs";
import { views } from "../web/operations/state.mjs";

test("guided progress follows recorded documents through six decisions",()=>{
  const bill={invoiced:true,closed:false,sold:false,returned:false};
  const journey=[
    {invoiced:false},
    {...bill,received:"0",outstanding:"1200"},
    {...bill,received:"720",outstanding:"480"},
    {...bill,received:"1176",outstanding:"24"},
    {...bill,received:"1176",outstanding:"0",closed:true},
    {...bill,received:"1176",outstanding:"0",closed:true,sold:true},
    {...bill,received:"1176",outstanding:"0",closed:true,sold:true,returned:true}
  ];
  assert.deepEqual(journey.map(position),[0,1,2,3,4,5,6]);
  assert.equal(steps.length,6);
  for (const step of steps) assert.ok(views[step.view] && step.title && step.why && step.todo);
});

test("progress never requests a document before it exists",async()=>{
  const gets=[];
  const api=rows=>({all:async path=>path==="/purchase-invoices"?rows:[],
    get:async path=>{gets.push(path);return {received:"720",outstanding:"480",closed:false};}});
  assert.equal(position(await facts(api([]))),0);
  assert.deepEqual(gets,[]);
  assert.equal(position(await facts(api([{invoice_ref:"OTHER"}]))),0);
  assert.equal(position(await facts(api([{invoice_ref:"INV-PK-001"}]))),2);
  assert.deepEqual(gets,["/purchase-invoices/INV-PK-001/reconciliation"]);
});

test("refusals and endings read as plain sentences with an alternative",()=>{
  assert.match(startMessage("CAPACITY_REACHED",60),/in use.*a minute.*INV-104/);
  assert.match(startMessage("TOO_MANY_STARTS",400),/7 minutes/);
  for (const code of ["CAPACITY_REACHED","TOO_MANY_STARTS","UNAVAILABLE"]) assert.doesNotMatch(startMessage(code,1),/_|undefined|NaN/);
  for (const reason of ["idle","expired","closed","failed","replaced","lost","interrupted","restarted",undefined])
    assert.match(endedMessage(reason),/^[A-Z].*\.$/);
});

test("lifecycle requests name the workspace the page knows",async t=>{
  const sent=[];
  t.mock.method(globalThis,"fetch",async(url,options)=>{
    sent.push([url,JSON.parse(options.body)]);
    return Response.json({error:{code:"WORKSPACE_CHANGED"}},{status:409});
  });
  await assert.rejects(end("old"),/WORKSPACE_CHANGED/);
  await assert.rejects(start("guided","old"),/WORKSPACE_CHANGED/);
  await assert.rejects(start("guided"),/WORKSPACE_CHANGED/);
  assert.deepEqual(sent,[["/visitor/end",{workspace:"old"}],["/visitor/session",{mode:"guided",replace:"old"}],["/visitor/session",{mode:"guided"}]]);
  assert.deepEqual([{state:"preparing"},{state:"ready"},{state:"ended"},{state:"none"},null].map(live),[true,true,false,false,false]);
});

test("a refused stale entry stays in its own journal and never touches the newer one",async t=>{
  const cache=new Map();
  globalThis.sessionStorage={getItem:k=>cache.get(k)??null,setItem:(k,v)=>cache.set(k,v),removeItem:k=>cache.delete(k)};
  t.after(()=>{ delete globalThis.sessionStorage; });
  const sent=[];
  t.mock.method(globalThis,"fetch",async(url,{headers})=>{
    sent.push(headers);
    return Response.json({error:{code:"WORKSPACE_CHANGED"}},{status:401});
  });
  const session=run=>({run,business:"b-"+run,actor:"manager",warehouses:["KHI"]});
  const newer=journalSlot(session("new"));
  cache.set(newer,"kept");
  const old=connect(session("old"));
  await assert.rejects(old.writer.submit({path:"/sales",body:{}}),{status:401});
  assert.equal(sent[0]["X-Workspace"],"old");
  assert.ok(old.writer.pending && cache.has(journalSlot(session("old"))));
  assert.equal(cache.get(newer),"kept");
  await assert.rejects(connect({...session("local"),token:"t"}).writer.submit({path:"/sales",body:{}}));
  assert.ok(!("X-Workspace" in sent[1]) && sent[1].Authorization==="Bearer t");
});

test("pages never promise that removal has finished",()=>{
  const folder=new URL("../web/hosted/",import.meta.url);
  const pages=readdirSync(folder).filter(name=>/\.(html|mjs)$/.test(name));
  assert.ok(pages.includes("demo.mjs") && pages.includes("index.html"));
  for (const name of pages) assert.doesNotMatch(readFileSync(new URL(name,folder),"utf8"),/\b(delet|eras|wiped|destroy)/i,name);
  const demo=readFileSync(new URL("demo.mjs",folder),"utf8");
  assert.match(demo,/This workspace is no longer available/);
  assert.match(demo,/You can start a fresh demonstration\./);
});
