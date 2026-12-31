# Branded hosting

The public demonstration and the INV-104 report share one address, [distrisuite.mubashar.tech](https://distrisuite.mubashar.tech/). A Cloudflare Worker answers for that name and fetches from two independent Azure origins. This page explains the design, then gives the steps to deploy it, check it and undo it.

## Design

```mermaid
flowchart LR
    V[Visitor browser] -->|distrisuite.mubashar.tech| W[Cloudflare Worker]
    W -->|/index.html| S[Azure Storage<br>INV-104 report]
    W -->|listed paths, shared key| A[Azure Container Apps<br>hosted demonstration]
    D[Direct visitor] -.->|generated Azure address| A
```

| Path | Served by |
| --- | --- |
| `/` | Landing page with the three choices |
| `/demo` | The visitor's workspace |
| `/example` | INV-104 report from the application |
| `/index.html` | INV-104 report from Azure Storage. Does not depend on the application |
| `/visitor/...`, `/api/v1/businesses/...` | Sessions and business requests |

**Why a Worker.** The deployed environment reports the limits of Azure Container Apps Express, which [does not support custom domains or managed certificates](https://learn.microsoft.com/en-us/azure/container-apps/express-overview). The Worker already owned the name and its certificate. Extending it adds no Azure resource. A redirect shows visitors the Azure address, and a frame would break the session cookie and the framing policy.

**Only listed traffic crosses.** The Worker rebuilds each request and response from allowed parts. The destination is a constant. [The Worker's own page](../infra/cloudflare/README.md) lists the rules.

**The browser's origin is checked before it is translated.** The application accepts a request only when `Origin` matches the host it was called on, which is the Azure address. The Worker first requires the visitor's `Origin` to be exactly the public address, then names the Azure address for the second hop. A request from any other site stops at the Worker. The application still applies its own check.

**Sessions are unchanged.** The application's `__Host-` cookie names no domain, so the browser ties it to the public address. It stays `HttpOnly`, `Secure` and `SameSite=Strict`. The Worker refuses to pass on a session cookie without those protections. Workspace identity, expiry, replacement and posting recovery remain decisions of the application.

**Start limits need a proven address.** The application allows six new workspaces per address in ten minutes. Azure vouches [only for the last address](https://learn.microsoft.com/en-us/azure/container-apps/ingress-overview) in `X-Forwarded-For`. Behind a Worker, that is a Cloudflare address shared by many visitors, so six starts would exhaust the limit for all of them. The Worker therefore sends the address Cloudflare observed together with a shared key. The application uses the address only when the key matches. Otherwise it falls back to Azure's address, so a wrong key makes the limit stricter instead of refusing visitors.

### Alternatives considered

| Option | Reason not chosen |
| --- | --- |
| Higher application limits with Cloudflare rate limiting | Weaker. The Worker rate limiting binding counts over 10 or 60 seconds, not ten minutes, and one direct visitor could take every slot |
| Accept only Cloudflare network ranges in Azure | Any Cloudflare customer can send from them, and it would block the rollback path |
| Mutual TLS | Express does not support client certificates |

### Trade-offs and limits

- **The Azure address stays reachable.** Direct visitors get the same application, its own origin checks and limits by their own address. They bypass only the Worker's checks. The total start limit, the four workspaces and each workspace's request limit apply to both routes. Someone with different IPv4 and IPv6 addresses can count twice. Keeping this route open means that rollback needs no change in Azure.
- **Whoever holds the key can choose an address** and avoid the per-visitor start limit. The key gives no access to a workspace.
- **Availability is best effort.** One replica serves everyone, scales to zero and has no standby. A restart, update or platform event ends every open workspace.
- **Cold starts are visible.** After a quiet period the first page waits for Azure to start a replica. After 60 seconds the visitor sees a short page that links to the independent report.
- **The report shares the Worker.** It does not need the application, but it cannot be served during a Worker failure, an Azure Storage outage or after the Cloudflare quota is used up. The [free plan](https://developers.cloudflare.com/workers/platform/limits/) allows 100,000 requests a day and 10 ms of processor time per request.
- **Cloudflare adds its own headers** to requests from a Worker, including `CF-Worker` with the zone name. The application ignores them.

## Deploy

Run from the repository root in Windows PowerShell. Read each section before running it. No command prints the key or takes it as an argument. Choose a quiet time, because the Azure step ends open workspaces.

The order matters. The application is updated first and keeps working through the redirect. The Worker follows. The redirect is disabled last.

**A new image is needed.** The previous image works behind the Worker, but it ignores the shared key, so all visitors would share six starts in ten minutes. It also contains the earlier landing page. No Azure resource is added.

### 1. Check the starting point

```powershell
git status --short                      # expect no output
git log --oneline -1                    # the reviewed commit
az account show --query "{name:name, state:state}" -o table

$Group = "rg-distrisuite-demo"
$App = "distrisuite-demo"
$Location = "uaenorth"
$Site = "https://distrisuite.mubashar.tech"
$Origin = "https://" + (az containerapp show -n $App -g $Group --query properties.configuration.ingress.fqdn -o tsv)
$Origin                                 # must equal the address in infra/cloudflare/application.mjs
$Previous = az containerapp show -n $App -g $Group --query "properties.template.containers[0].image" -o tsv
$Previous                               # write this down for rollback

curl.exe -sI "$Site/"                   # 302 to the Azure address
curl.exe -sI "$Site/index.html"         # 200, the existing report
```

Then identify the Worker. The name comes from `wrangler.jsonc`.

```powershell
cd infra/cloudflare
npm ci
npm test
npx --no-install wrangler login         # opens a browser. Use the account that owns mubashar.tech
npx --no-install wrangler whoami
npx --no-install wrangler deployments list   # write down the current version ID
npx --no-install wrangler deploy --dry-run
cd ../..
```

If `deployments list` finds no Worker, stop. In **Workers & Pages**, open the Worker whose **Domains** include `distrisuite.mubashar.tech` and compare its name with `wrangler.jsonc`. Deploying under another name would create a second Worker.

### 2. Create the shared key

Use a password manager. Generate 64 letters and digits without symbols or spaces, and save the entry as the DistriSuite proxy key. The application accepts 32 to 256 visible characters.

The key is entered twice, at one Azure prompt and one Cloudflare prompt. Both hide the input. Copy it from the password manager only when a prompt is waiting, and let the manager clear the clipboard afterwards. Windows clipboard history (**Settings > System > Clipboard**) keeps copies, so turn it off first.

Do not put the key in a variable, script, file, command argument or chat. PowerShell saves every command line in its history file. If the key is ever pasted at the ordinary `PS>` prompt, treat it as exposed and generate another.

### 3. Update the application

Build, check and publish the image as in [section 2 of the Azure guide](hosted-demo-deployment.md#2-publish-the-image), which sets `$Pinned`. Record the current configuration for comparison. This shows setting and secret names, not secret values.

```powershell
$AppFields = "{image:properties.template.containers[0].image, cpu:properties.template.containers[0].resources.cpu, memory:properties.template.containers[0].resources.memory, env:properties.template.containers[0].env[].name, secrets:properties.configuration.secrets[].name, scale:properties.template.scale, external:properties.configuration.ingress.external, insecure:properties.configuration.ingress.allowInsecure, port:properties.configuration.ingress.targetPort}"
$EnvFields = "{domain:properties.defaultDomain, logs:properties.appLogsConfiguration, profiles:properties.workloadProfiles}"
az containerapp show -n $App -g $Group --query $AppFields -o json
az containerapp env show -n "$App-env" -g $Group --query $EnvFields -o json
```

This command shows a preview, then asks whether to continue. It asks once for `proxyKey`.

```powershell
az deployment group create --confirm-with-what-if --resource-group $Group --template-file infra/container-app.bicep --parameters appName=$App location=$Location image=$Pinned
```

**Read the preview before answering.** It contains more than the real changes. Microsoft documents that what-if [cannot resolve `reference` expressions and can report default properties as deleted](https://learn.microsoft.com/en-us/azure/azure-resource-manager/templates/deploy-what-if).

| Preview | Meaning | What to do |
| --- | --- | --- |
| Container app: new image, `proxy-key` secret, `DISTRI_DEMO_PROXY_KEY` setting | The intended change | Check that the image digest equals `$Pinned` |
| A value changes to text such as `[reference(...)]` or `[listKeys(...)]`. Expected for `DISTRI_DEMO_ORIGINS` and the environment's log settings | The template reads the value from another resource, and the preview cannot | Find the expression in `container-app.bicep`. It must point to this deployment's own environment or log workspace |
| A property that the template does not mention is shown as removed | Often a default that Azure filled in | Look the property up. Accept it only if its present value is the documented default |
| `terminationGracePeriodSeconds`, ingress exposure, port, size, probes, scale or location changes | Not expected | Answer **n** and investigate |
| A resource is created, deleted or replaced, or the storage account is modified | Not expected | Answer **n** and investigate |
| A resource is marked *Ignore*, or a diagnostic says that analysis was incomplete | The preview does not cover it. Other resources in the group, such as the storage account, are normally ignored | Confirm that the template does not contain it |

Explaining a difference is not approving it. If any line remains unexplained, answer **n**. Nothing has been deployed at that point.

Afterwards, run the two recording commands again. Only the image, one setting name and one secret name should differ. The environment's domain must be unchanged, because the Worker contains it.

```powershell
curl.exe -s "$Origin/health/ready"      # {"status":"ready"}
curl.exe -s -o NUL -w "%{http_code}\n" "$Origin/demo/"   # 404. The previous image answered 307
```

Open `$Origin/` and start the walkthrough. The existing public redirect now leads to this version.

### 4. Update the Worker

**Both commands change the live Worker.** `wrangler secret put` is not a preparation step. It [creates a new version and deploys it immediately](https://developers.cloudflare.com/workers/configuration/secrets/). That version still has the earlier code, which does not read the secret, so the report should be unaffected. Check it before continuing. `wrangler deploy` then replaces the code.

```powershell
cd infra/cloudflare
npx --no-install wrangler secret put PROXY_KEY     # paste at the hidden prompt. Live at once
curl.exe -sI "$Site/index.html"                    # still 200
npx --no-install wrangler secret list              # names only
npx --no-install wrangler deploy                   # live at once
npx --no-install wrangler deployments list         # two new entries since step 1
cd ../..
```

The version to return to is the one recorded in step 1, not the one created by `secret put`.

The redirect still answers `/`, because Cloudflare applies it before the Worker. The other paths can already be checked.

```powershell
curl.exe -sI "$Site/demo"               # 200, no location header
curl.exe -sI "$Site/example"            # 200, policy starts with default-src 'none'
curl.exe -sI "$Site/index.html"         # 200, same policy as before
curl.exe -s  "$Site/visitor/session"    # {"state":"none","available":true}
curl.exe -s -o NUL -w "%{http_code}\n" -X POST -H "Content-Type: application/json" -d "{}" "$Site/visitor/session"   # 403
curl.exe -s -o NUL -w "%{http_code}\n" "$Site/health/live"   # 404
```

If the redirect rule covers more than `/`, these answer 302. Its expression in the next step shows which paths it matches. Continue only if every other answer is as listed.

### 5. Disable the redirect

1. In the Cloudflare dashboard, open **mubashar.tech**, then **Rules**.
2. Find the redirect rule for `distrisuite.mubashar.tech`. Take a screenshot of its expression, target and 302 status.
3. Switch the rule **off**. Do not delete it, since it is the rollback.

**DNS needs no change.** The Worker's custom domain already manages the record and certificate. Do not add a CNAME to Azure.

```powershell
curl.exe -s -D - -o NUL "$Site/"        # 200, no location header, content-security-policy present
curl.exe -sI "http://distrisuite.mubashar.tech/"   # a permanent redirect to the https address
```

### 6. Accept the result

Keep the address bar on `distrisuite.mubashar.tech` throughout.

1. **First visit.** In a private window, the landing page shows no message about an earlier workspace.
2. **Guided.** Complete the walkthrough. Expect 928 sellable, 18 held, 946 on site and PKR 20,000.
3. **Second visitor.** In another browser, open the interactive demo. Expect 9,124 sellable, 15 held, 9,139 on site, PKR 4,128 and 219 stock movements. Record a sale. The first visitor's figures stay the same.
4. **Interrupted posting.** In the browser's developer tools, choose **Offline**, confirm a sale, go back online and retry. Expect one sale and one stock movement.
5. **Closing.** Choose **Offline** and then **End demonstration**. The page says that closing was not confirmed. Go back online and choose **Try closing again**. The start page shows no message about an earlier workspace.
6. **Stale tab.** Open the same workspace in two tabs. From the landing page, replace it. The old tab reports that its workspace is no longer available.
7. **Report.** `$Site/index.html` and `$Site/example` both show INV-104.
8. **Phone.** Repeat the first two checks on mobile data.
9. **Visitor addresses.** Follow the application log while starting a workspace.

   ```powershell
   az containerapp logs show -n $App -g $Group --follow
   ```

   `start_accepted` must show `"client_source": "proxy"`. The value `proxy_refused` means that the two keys differ. From one network, start more than six workspaces in ten minutes and expect a refusal. A phone on mobile data must still be accepted. Then repeat the refused start with a forged address. It must not be accepted.

   ```powershell
   '{"mode":"guided"}' | Set-Content -Encoding ascii "$env:TEMP\start.json"
   curl.exe -s -o NUL -w "%{http_code}\n" -H "Origin: $Site" -H "Content-Type: application/json" -H "CF-Connecting-IP: 192.0.2.1" --data-binary "@$env:TEMP\start.json" "$Site/visitor/session"
   Remove-Item "$env:TEMP\start.json"
   ```

10. **Cold start.** Close every tab, wait 20 minutes and confirm that no replica runs. Then time the first page. It should finish well inside 60 seconds.

   ```powershell
   az containerapp replica list -n $App -g $Group -o table
   curl.exe -s -o NUL -w "%{http_code} %{time_total}s\n" "$Site/"
   ```

If the browser console reports a blocked Cloudflare script, disable automatic Web Analytics for this host. The page policy blocks it by design.

## Roll back

There are three separate layers. Restoring one leaves the others as they are.

| Restore | Effect | Still in place |
| --- | --- | --- |
| **Root redirect** | `/` sends visitors to the Azure address | The new Worker still serves `/demo`, `/index.html` and every other path. The new application still runs |
| **Worker** | Every path uses the earlier Worker, which serves only the report at `/` and `/index.html`. `/demo` and `/example` return 404 | The application. Without the redirect, the public address offers no interactive demonstration |
| **Application** | The earlier image runs again, and all open workspaces end | The Worker. Through it, all visitors share one start limit |

The redirect helps when the Worker's handling of the demonstration is at fault. It does not help when the application has failed, because it leads to the same application. In that case, `/index.html` remains the alternative.

Sessions belong to one address. After the redirect returns, a visitor with an open workspace can still reach it at `/demo` on the public address while the new Worker is live. At the Azure address the same visitor starts without a workspace.

**Redirect only.** Switch the rule from step 5 on, then check it.

```powershell
curl.exe -sI "$Site/"                   # 302 to the Azure address
curl.exe -sI "$Site/index.html"         # 200
```

**Everything.** To return to the state recorded in step 1, restore the layers in this order.

1. Switch the redirect on and check it as above.
2. Roll the Worker back. This is a live change. Visitors with an open workspace on the public address lose access to it, and it closes after 15 idle minutes.

   ```powershell
   cd infra/cloudflare
   npx --no-install wrangler rollback VERSION_ID    # the version from step 1
   npx --no-install wrangler deployments list
   cd ../..
   ```

   Cloudflare does not document whether a rollback restores or keeps secret values. The earlier Worker does not read `PROXY_KEY`. Before deploying the new Worker again, set the secret again.
3. Deploy `$Previous` with the current template. Enter the same key and read the preview as in step 3. The earlier image ignores the key.

   ```powershell
   az deployment group create --confirm-with-what-if --resource-group $Group --template-file infra/container-app.bicep --parameters appName=$App location=$Location image=$Previous
   ```

4. Repeat the two `curl.exe` checks and open the demonstration once.

## Replace the key

Generate a new entry as in step 2. Repeat the Azure deployment with it and the image that is already running, restart the revision, then run `wrangler secret put PROXY_KEY`, which takes effect immediately. The restart matters because Azure [does not apply a changed secret](https://learn.microsoft.com/en-us/azure/container-apps/manage-secrets) to a running revision. It ends all open workspaces. Until both sides match, visitors share one start limit.

```powershell
$Revision = az containerapp show -n $App -g $Group --query properties.latestRevisionName -o tsv
az containerapp revision restart -n $App -g $Group --revision $Revision
```

## Watch cost

The Worker adds no Azure resource. Compute is charged as described in the [Azure guide](hosted-demo-deployment.md#6-control-cost).

- Any visit to `/`, `/demo` or `/example` can wake the replica, including visits from crawlers. Unlisted paths and `/index.html` cannot.
- In **Cost Management**, create a monthly budget scoped to `rg-distrisuite-demo`. An amount of USD 10 with email alerts at 50, 80 and 100 percent of actual cost, and at 100 percent of forecast cost, gives early notice on a USD 100 student credit. Adjust it to the credit that remains. A budget [warns but does not stop spending](https://learn.microsoft.com/en-us/azure/cost-management-billing/costs/tutorial-acm-create-budgets). Cost data typically arrives 8 to 24 hours late and budgets are evaluated once a day, so an alert can follow the spending by more than a day.
- For the first week, check cost daily, along with the replica count in **Metrics** and the Worker's requests and errors in Cloudflare.
- To take the demonstration offline, disable the application's ingress as in the [Azure guide](hosted-demo-deployment.md#6-control-cost) and confirm that no replica remains. The public `/` then shows a short page that links to the report. This ends new use of the application. It is not a spending limit, because storage and stored logs can still be charged.
