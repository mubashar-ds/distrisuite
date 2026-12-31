// Runs the unmodified Worker in workerd, in front of a local container.
// Used by integration.container. It reaches neither Cloudflare nor Azure.
//
// node integration/branded_proxy.mjs CONTAINER_PORT   (the proxy key arrives in PROXY_KEY)
import {createRequire} from "node:module";
import {readFileSync} from "node:fs";
import {request as send} from "node:http";

const folder = new URL("../infra/cloudflare/",import.meta.url);
const {Miniflare,Response} = createRequire(new URL("package.json",folder))("miniflare");
const application = Number(process.argv[2]);
const lost = new Set();

// Stands in for Azure ingress. It sees one Cloudflare address for every visitor.
async function outbound(request) {
  const url = new URL(request.url);
  if (url.hostname.endsWith(".web.core.windows.net"))
    return new Response("<h1>Independent INV-104 report</h1>",{headers:{"Content-Type":"text/html"}});
  if (!url.hostname.endsWith(".azurecontainerapps.io")) throw Error("Unexpected destination "+url.hostname);
  const body = Buffer.from(await request.arrayBuffer());
  const headers = {...Object.fromEntries(request.headers),host:url.host,"x-forwarded-for":"198.51.100.7","content-length":body.length};
  delete headers["transfer-encoding"];
  const answer = await new Promise((resolve,reject)=>{
    const call = send({host:"127.0.0.1",port:application,path:url.pathname+url.search,method:request.method,headers},reply=>{
      const parts = [];
      reply.on("data",part=>parts.push(part)).on("end",()=>resolve({reply,content:Buffer.concat(parts)})).on("error",reject);
    });
    call.on("error",reject).end(body);
  });
  // The application has committed this posting. Lose its first reply on the way back.
  const key = request.headers.get("Idempotency-Key") ?? "";
  if (key.startsWith("lose-reply-") && !lost.has(key)) {
    lost.add(key);
    return new Response("upstream connect error",{status:503,headers:{"Content-Type":"text/plain"}});
  }
  const result = new Headers();
  for (let i=0;i<answer.reply.rawHeaders.length;i+=2)
    if (!["connection","keep-alive","transfer-encoding","content-length"].includes(answer.reply.rawHeaders[i].toLowerCase()))
      result.append(answer.reply.rawHeaders[i],answer.reply.rawHeaders[i+1]);
  return new Response(request.method==="HEAD"?null:answer.content,{status:answer.reply.statusCode,headers:result});
}

const names = ["worker.mjs","application.mjs","report.mjs","bounded.mjs"];
const modules = Object.fromEntries(names.map(name=>[name,{type:"esm",contents:readFileSync(new URL(name,folder),"utf8")}]));
const {compatibility_date:compatibilityDate} = JSON.parse(readFileSync(new URL("wrangler.jsonc",folder),"utf8").replace(/^\s*\/\/.*$/gm,""));
const server = new Miniflare({
  host:"127.0.0.1", port:0, https:true, cf:false, telemetry:{enabled:false},
  workers:[{
    config:{name:"distrisuite-demo", compatibilityDate, manifest:{mainModule:"worker.mjs",modules},
      env:{PROXY_KEY:{type:"text",value:process.env.PROXY_KEY}}},
    dev:{outboundService:{type:"fetcher",handler:outbound}}
  }]
});
console.log(JSON.stringify({port:Number((await server.ready).port)}));
process.stdin.resume().on("end",async()=>{ await server.dispose(); process.exit(0); });
