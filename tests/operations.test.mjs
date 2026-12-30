import test from "node:test";
import assert from "node:assert/strict";
import { number, money, signed, timestamp } from "../web/operations/format.mjs";
import { conversion } from "../web/operations/forms.mjs";
import { pages, posting, Failure, journalSlot, validCode } from "../web/operations/api.mjs";
import { screens, eligible, latest, loadData, details, pendingSummary } from "../web/operations/state.mjs";

test("demo codes accept only 8 to 64 visible ASCII characters, without trimming",()=>{
  for(const size of [8,64]) assert.ok(validCode("!"+"a".repeat(size-2)+"~"));
  for(const value of ["","a".repeat(7),"a".repeat(65)," "+"a".repeat(64)+" ",
    " aaaaaaaa","aaaaaaaa ","a bbbbbb","aaaaaaaa\n","aaaaaaaa\t","é".repeat(8),"📦".repeat(33)])
    assert.ok(!validCode(value));
});

test("decimal display preserves large counts, leading zeros in fractions and sign", () => {
  assert.equal(number("9007199254740993"), "9,007,199,254,740,993");
  assert.equal(signed("-9007199254740993"), "-9,007,199,254,740,993");
  assert.equal(money("PKR", "922337202826484029566279717351587.8201"), "PKR 922,337,202,826,484,029,566,279,717,351,587.8201");
  assert.equal(money("USD", "20000.0000"), "USD 20,000.00");
  assert.equal(money("USD", "2.0001"), "USD 2.0001");
});

test("keyset pages retain offset, microseconds and cursor verbatim", async () => {
  const start = "2026-12-30T10:03:25.123456+05:00";
  const cursor = JSON.stringify([start,"receipt","GR-1",1]);
  const rows = await pages(async path => {
    const url = new URL(path, "http://local");
    assert.equal(url.searchParams.get("start"), start);
    if (!url.searchParams.has("after")) return {items:[1],next_cursor:cursor};
    assert.equal(url.searchParams.get("after"),cursor);
    return {items:[2],next_cursor:null};
  }, "/inventory/movements", {start});
  assert.deepEqual(rows,[1,2]);
  await assert.rejects(pages(async () => ({items:[],next_cursor:"a"}), "/x"));
});

test("repeated clicks and reload after lost acknowledgment reuse one operation", async () => {
  const cache = new Map();
  const storage = {getItem:k=>cache.get(k),setItem:(k,v)=>cache.set(k,v),removeItem:k=>cache.delete(k)};
  const calls = [];
  const send = async op => {
    calls.push(op);
    if(calls.length === 1) throw new Error("offline");
    return "saved";
  };
  const first = posting(send,storage,"run");
  const action = {path:"/sales", body:{sale_ref:"SO-1"}};
  const attempt = first.submit(action);
  await assert.rejects(first.submit(action));
  await assert.rejects(attempt);
  const next = posting(send,storage,"run");
  await assert.rejects(next.submit(action));
  assert.equal(await next.retry(),"saved");
  assert.deepEqual(calls[0],calls[1]);
  assert.equal(calls.length,2);
  assert.equal(cache.size,0);
});

test("definitive refusal permits correction while unknown outcome stays locked", async () => {
  const store = {getItem:()=>null,setItem(){},removeItem(){}};
  for (const status of [409,422,503,401]) {
    const writer = posting(async () => { throw new Failure(status,"REJECTED"); },store,"key");
    await assert.rejects(writer.submit({path:"/sales",body:{}}));
    assert.equal(Boolean(writer.pending),status===503 || status===401);
  }
});

test("read-only navigation and data never request financial resources",async () => {
  const permissions = ["inventory:read","movements:read","skus:read","warehouses:read"];
  assert.deepEqual(screens(permissions),["overview","inventory","movements"]);
  const visited = [];
  const read=async path=>{visited.push(path);return [];};
  const data = await loadData({all:read,get:read},permissions,"overview");
  assert.deepEqual(visited.sort(),["/overview","/recent-movements","/skus","/warehouses"]);
  assert.deepEqual(data.moves,[]);
  visited.length=0;
  await loadData({all:read,get:read},permissions,"inventory");
  assert.deepEqual(visited.sort(),["/inventory/balances","/recent-movements","/skus","/warehouses"]);
});

test("physical and sellable preview stays exact at the count limit",()=>{
  assert.deepEqual(conversion("60",12,"12"),{physical:720n,sellable:708n});
  assert.deepEqual(conversion("2",1,"0"),{physical:2n,sellable:2n});
  assert.deepEqual(conversion("3",24,"72"),{physical:72n,sellable:0n});
  assert.deepEqual(conversion("2147483647",2147483647,"9007199254740993"),
    {physical:4611686014132420609n,sellable:4602678814877679616n});
  for(const v of ["","-1","01","1e2","0.1"," "]) {
    assert.ok(conversion(v,12,"0").error);
    assert.ok(conversion("1",12,v).error);
  }
  for(const v of ["0","2147483648"]) assert.ok(conversion(v,12,"0").error);
  assert.ok(conversion("1",12,"13").error);
  assert.ok(conversion("2147483647",2147483647,"4611686014132420610").error);
});

test("business dates cross midnight and offsets distinguish repeated local hours",()=>{
  const instant="2026-12-31T19:30:45.123456Z";
  for(const [zone,pattern] of [
    ["Asia/Karachi",/01 Jan 2027.*00:30:45/],["Asia/Dubai",/31 Dec 2026.*23:30:45/],
    ["UTC",/31 Dec 2026.*19:30:45/],["Europe/London",/31 Dec 2026.*19:30:45/],
    ["America/New_York",/31 Dec 2026.*14:30:45/]
  ]) assert.match(timestamp(instant,zone),pattern);
  assert.match(timestamp("2026-03-29T01:00:00Z","Europe/London"),/02:00:00 GMT\+1/);
  assert.match(timestamp("2026-11-01T05:30:00Z","America/New_York"),/01:30:00 GMT-4/);
  assert.match(timestamp("2026-11-01T06:30:00Z","America/New_York"),/01:30:00 GMT-5/);
});

test("broken later pages never return a partial list",async()=>{
  let calls=0;
  await assert.rejects(pages(async()=>{
    if(++calls===2) throw Error("interrupted");
    return {items:[1],next_cursor:"next"};
  },"/sales"),/interrupted/);
  await assert.rejects(pages(async()=>({items:[],next_cursor:"bad"}),"/sales"));
});

test("receiving prefers pending invoices and preserves explicit invoice selection",async()=>{
  const invoices=[{invoice_ref:"A"},{invoice_ref:"Z"}];
  const api={
    all:async(path,query)=>{
      assert.equal(path,"/supplier-discrepancies");
      assert.deepEqual(query,{closed:false});
      return [{invoice_ref:"A",outstanding:"10"}];
    },
    get:async path=>({path,lines:[]})
  };
  const pending=await details(api,{invoices},{view:"receiving"});
  assert.equal(pending.review.path,"/purchase-invoices/A/reconciliation");
  const chosen=await details(api,{invoices},{view:"receiving",ref:"Z"});
  assert.equal(chosen.review.path,"/purchase-invoices/Z/reconciliation");
});

test("receiving starts on the first outstanding line by number, even with gaps",async()=>{
  const lines=[
    {line_no:1,sku:"water",billed:"100",received:"100",outstanding:"0"},
    {line_no:2,sku:"juice",billed:"200",received:"150",outstanding:"50"},
    {line_no:3,sku:"soap",billed:"300",received:"300",outstanding:"0"}
  ];
  const api={get:async()=>({closed:false,lines}),all:async()=>[{pack:"each",factor:1}]};
  const load=()=>details(api,{invoices:[{invoice_ref:"A"}]},{view:"receiving",ref:"A"});
  assert.equal((await load()).receivingLine,2);
  lines[1].line_no=7;
  lines.push({line_no:9,sku:"water",outstanding:"12"});
  assert.equal((await load()).receivingLine,7);
});

test("closed and fully received open invoices offer no new receipt",async()=>{
  for(const closed of [false,true]) {
    const api={get:async()=>({closed,lines:[{line_no:1,sku:"water",outstanding:"0"}]}),
      all:async()=>assert.fail("No packaging needed")};
    const data=await details(api,{invoices:[{invoice_ref:"A"}]},{view:"receiving",ref:"A"});
    assert.equal(data.receivingLine,undefined);
    assert.equal(data.review.closed,closed);
  }
});

test("return limits use exact base units",()=>{
  assert.ok(eligible("9007199254740993","1","9007199254740993"));
  assert.ok(!eligible("9007199254740993","1","9007199254740992"));
  assert.ok(!eligible("1","2","3"));
});

test("only the latest load can paint data or failures",async () => {
  const events = [];
  const run = latest(v=>events.push(v));
  let release;
  const slow = run(()=>new Promise(resolve=>{release=resolve;}));
  await run(async()=>[]);
  release(["stale"]);
  await slow;
  assert.deepEqual(events,[{loading:true},{loading:true},{data:[]}]);
  await run(async()=>{throw new Error("offline");});
  assert.equal(events.at(-1).error.message,"offline");
});

test("journal scope survives reauthentication only within the same assignment and run",()=>{
  const session={run:"one",actor:"manager",business:"company",warehouses:["A","B"]};
  const slot=journalSlot(session);
  assert.equal(slot,journalSlot({...session,token:"new",warehouses:["B","A"]}));
  for(const change of [{run:"two"},{business:"other"},{actor:"observer"},{warehouses:["B"]}])
    assert.notEqual(slot,journalSlot({...session,...change}));
});

test("denial on replay cannot resolve an interrupted warehouse posting",async()=>{
  const record={path:"/sales",body:{warehouse:"A",sale_ref:"SO-41"}};
  const attempts=[];
  const writer=posting(async op=>{
    attempts.push(structuredClone(op));
    if(attempts.length===1) throw new Error("offline");
    if(attempts.length===2) throw new Failure(403,"FORBIDDEN");
    return "recovered";
  },{getItem:()=>null,setItem(){},removeItem(){}},"run");
  await assert.rejects(writer.submit(record));
  record.body.warehouse="B";
  await assert.rejects(writer.retry());
  assert.deepEqual(writer.pending,attempts[0]);
  assert.equal(await writer.retry(),"recovered");
  assert.deepEqual(attempts[2],attempts[0]);
});

test("an unconfirmed entry is summarized for its operator, whatever the document",()=>{
  const names={product:()=>"Spring water",warehouse:()=>"Karachi Central",supplier:()=>"Mehran Beverages"};
  const pack={sku:"00001",pack:"carton",factor:12};
  for(const [path,body,expected] of [
    ["/purchase-invoices",{invoice_ref:"INV-1",supplier:"S1",currency:"PKR",lines:[{...pack,packs:100,unit_price:"500"}]},
      [["Purchase invoice","INV-1"],["Supplier","Mehran Beverages"],
        ["Spring water","100 × carton (12) = 1,200 units · PKR 500.00 per unit"]]],
    ["/purchase-invoices/INV-1/receipts",{receipt_ref:"GR-1",warehouse:"A",lines:[{...pack,invoice_line_no:1,packs:60,damaged:"12"}]},
      [["Receipt","GR-1"],["Purchase invoice","INV-1"],["Warehouse","Karachi Central"],
        ["Spring water","60 × carton (12) = 720 units · 12 damaged"]]],
    ["/purchase-invoices/INV-1/closure",{},
      [["Delivery closure","INV-1"],["Effect","Units still outstanding become confirmed missing"]]],
    ["/sales",{sale_ref:"SO-1",warehouse:"A",currency:"PKR",lines:[{...pack,packs:20,unit_price:"600.5"}]},
      [["Sale","SO-1"],["Warehouse","Karachi Central"],
        ["Spring water","20 × carton (12) = 240 units · PKR 600.50 per unit"]]],
    ["/sales/SO-1/returns",{return_ref:"RT-1",line_no:1,returned_units:"9007199254740993",damaged_units:"2"},
      [["Customer return","RT-1"],["Sale","SO-1 · Line 1"],["Returned units","9,007,199,254,740,993"],["Damaged units","2"]]]
  ]) assert.deepEqual(pendingSummary({path,body,key:"private-key"},names),expected);
});

test("an unconfirmed entry falls back to codes and never shows its key",()=>{
  const operation={path:"/purchase-invoices/INV-1/receipts",key:"private-key",
    body:{receipt_ref:"GR-1",warehouse:"A",lines:[{sku:"00001",pack:"each",factor:1,packs:2147483647,damaged:"0"}]}};
  const before=structuredClone(operation);
  const text=JSON.stringify(pendingSummary(operation));
  assert.match(text,/"Warehouse","A"/);
  assert.match(text,/"00001","2,147,483,647 × each \(1\) = 2,147,483,647 units/);
  assert.ok(!text.includes("private-key"));
  assert.deepEqual(operation,before);
});
