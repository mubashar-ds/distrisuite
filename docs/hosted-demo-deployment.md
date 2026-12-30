# Deploy the hosted demonstration to Azure Container Apps

Manual steps for Windows PowerShell. Nothing here has been run against Azure yet. The commands create billable resources, so read a section before running it.

The existing [static site](../infra/README.md) and [Cloudflare Worker](../infra/cloudflare/README.md) stay exactly as they are. The demonstration gets its own address.

## 1. Prepare

```powershell
az login
az account show --query "{name:name, state:state}" -o table
az extension add --name containerapp --upgrade
az provider register --namespace Microsoft.App --wait
az provider register --namespace Microsoft.OperationalInsights --wait

$Group = "rg-distrisuite-demo"
$App = "distrisuite-demo"
$Location = az group show --name $Group --query location -o tsv
```

Azure for Students subscriptions often allow only certain regions. If step 3 reports a policy error, choose an allowed region and pass it as `location`.

## 2. Publish the image

| Registry | Cost | Notes |
| --- | --- | --- |
| GitHub Container Registry, public package | No charge for public packages at the time of writing | **Recommended.** Azure needs no registry credential. The source is already public and the image contains no secrets |
| Azure Container Registry, Basic | Fixed daily charge | Private. Needs a managed identity with `AcrPull` and a `registries` entry in the template |
| Docker Hub, public repository | No charge | Pull limits can delay a cold start |

Build from a clean checkout of the reviewed commit, then run the [local checks](hosted-demo.md#check-it-locally) on that exact image. Sign in with a token limited to `write:packages` and paste it at the prompt, not on the command line.

```powershell
git status --short          # expect no output
$Commit = git rev-parse --short HEAD
$Image = "ghcr.io/mubashar-ds/distrisuite-demo"
docker build --platform linux/amd64 -t "${Image}:$Commit" .
docker login ghcr.io -u mubashar-ds
docker push "${Image}:$Commit"
docker logout ghcr.io
$Pinned = docker inspect --format '{{index .RepoDigests 0}}' "${Image}:$Commit"
$Pinned                     # ghcr.io/mubashar-ds/distrisuite-demo@sha256:...
```

Make the package public in its GitHub settings. While signed out, `docker pull $Pinned` should succeed. Deploy by digest, so a moved tag cannot change what runs.

The base images are pinned by digest and Python packages by lockfile. PostgreSQL 18 comes from the PostgreSQL project's signed repository at its current minor version, so a later build can pick up security fixes and will not be byte-identical.

## 3. Create the environment and application

[container-app.bicep](../infra/container-app.bicep) creates a Log Analytics workspace, a Consumption environment and the application. Preview it first.

```powershell
az deployment group what-if --resource-group $Group --template-file infra/container-app.bicep --parameters appName=$App location=$Location image=$Pinned
az deployment group create  --resource-group $Group --template-file infra/container-app.bicep --parameters appName=$App location=$Location image=$Pinned
$Origin = az deployment group show -g $Group -n container-app --query properties.outputs.origin.value -o tsv
```

The preview should list three resources to create and no change to the storage account.

| Setting | Value | Reason |
| --- | --- | --- |
| Size | 1 vCPU, 2 GiB | See the [measurements](hosted-demo.md#measurements) |
| Replicas | 0 to 1 | Workspaces live in one replica. **Never raise the maximum** |
| Cooldown | 900 seconds | The default of 300 could remove the replica while a visitor's 15-minute idle limit is still running |
| Ingress | External, HTTPS only, port 8080 | PostgreSQL listens only on the container's loopback address |
| Startup and readiness | `/health/ready` | Passes once workspaces can be created |
| Liveness | `/health/live` | Fails only when every slot is stuck in cleanup |
| Shutdown | 30 seconds | Local stop with four workspaces took 2 to 4 seconds |
| Temporary storage | 4 GiB, set by the vCPU size | Four workspaces used 150 MB. Under 300 MB free, new workspaces are refused |

The image runs as user 10001 and holds no secrets. All credentials are created per workspace at run time.

## 4. Verify

```powershell
curl.exe -s "$Origin/health/ready"      # {"status":"ready"}. The first call also wakes the replica
curl.exe -sI "$Origin/"                 # 200, with content-security-policy and strict-transport-security
curl.exe -s -o NUL -w "%{http_code}" -X POST "$Origin/visitor/session"   # 403, no trusted origin
```

Then in a browser:

1. Complete the guided walkthrough. Expect 928 sellable, 18 held, 946 on site and PKR 20,000.
2. Open the interactive demo in a private window at the same time. Expect 9,124 sellable. Record a sale and confirm that the first window is unchanged.
3. Refresh both windows. Both should keep their workspace.
4. Restart the revision and refresh. Expect the message that the workspace is no longer available and that the service may have restarted.
5. From one network, start more than six workspaces in ten minutes, choosing **End demonstration** in between. Expect a refusal. Check from a phone on mobile data that another network is still accepted. This confirms that Azure's forwarded client address is being used.
6. Leave it unused for 20 minutes, then confirm that it scaled to zero.

```powershell
az containerapp replica list -n $App -g $Group -o table
$Revision = az containerapp revision list -n $App -g $Group --query "[0].name" -o tsv
az containerapp revision restart -n $App -g $Group --revision $Revision
```

Keep the generated address private until these checks pass.

## 5. Monitor

```powershell
az containerapp logs show -n $App -g $Group --follow
```

Logs are one JSON object per line, with random workspace identifiers. They contain no cookies, tokens, request bodies, document references or network addresses. In Log Analytics:

```kusto
ContainerAppConsoleLogs_CL
| where ContainerAppName_s == "distrisuite-demo"
| extend entry = parse_json(Log_s)
| summarize count() by tostring(entry.event), tostring(entry.reason), bin(TimeGenerated, 1h)
```

| Event | Meaning |
| --- | --- |
| `workspace_ready` | Includes `setup_ms`. Rising values suggest CPU pressure |
| `start_refused` | `CAPACITY_REACHED` or `TOO_MANY_STARTS`. Frequent entries show demand or abuse |
| `workspace_failed`, `workspace_unreachable` | Investigate if repeated |
| `workspace_quarantined` | Cleanup could not be confirmed. Capacity is reduced until a retry succeeds |

## 6. Control cost

- At zero replicas there is no compute charge. While a replica runs, it is billed at the active rate, because the lower idle rate applies only with a minimum above zero.
- The [monthly free grant](https://learn.microsoft.com/en-us/azure/container-apps/billing) is 180,000 vCPU-seconds and 360,000 GiB-seconds per subscription. At 1 vCPU and 2 GiB, both last **50 running hours**. After that, use the [current prices](https://azure.microsoft.com/pricing/details/container-apps/) for your region.
- Each separate visit adds up to about 15 minutes of cooldown. An open page checks in once a minute until its workspace closes, which is at most one hour.
- Anyone, including crawlers, can wake the replica. The worst case is one replica running all month, about 730 hours.
- Log Analytics is capped at 0.1 GB a day.

Create a budget with an email alert in **Cost Management** before sharing the address. A budget warns. It does not stop spending. To close the demonstration to visitors, disable ingress. The replica then stops after the cooldown:

```powershell
az containerapp ingress disable -n $App -g $Group
```

## 7. Add a custom domain

Use a separate name such as `demo.distrisuite.mubashar.tech`. Do not reuse `distrisuite.mubashar.tech`, which belongs to the static Worker.

1. Get the DNS values.

   ```powershell
   $Domain = "demo.distrisuite.mubashar.tech"
   az containerapp show -n $App -g $Group --query "{cname:properties.configuration.ingress.fqdn, txt:properties.customDomainVerificationId}" -o yaml
   ```

2. In Cloudflare, add a `CNAME` for the name pointing to `cname`, and a `TXT` record at `asuid.demo.distrisuite` containing `txt`. Set the `CNAME` to **DNS only**. Azure cannot issue or renew its [managed certificate](https://learn.microsoft.com/en-us/azure/container-apps/custom-domains-managed-certificates) through the Cloudflare proxy.
3. Bind the name. This also creates the certificate and can take several minutes.

   ```powershell
   az containerapp hostname add  -n $App -g $Group --hostname $Domain
   az containerapp hostname bind -n $App -g $Group --hostname $Domain --environment "$App-env" --validation-method CNAME
   ```

4. Redeploy so the application accepts the new address. Until then it answers 403. **Pass these two parameters in every later deployment**, or the binding is removed.

   ```powershell
   $Certificate = az containerapp env certificate list -n "$App-env" -g $Group --managed-certificates-only --query "[?properties.subjectName=='$Domain'].id" -o tsv
   az deployment group create --resource-group $Group --template-file infra/container-app.bicep --parameters appName=$App location=$Location image=$Pinned customDomain=$Domain certificateId=$Certificate
   ```

5. Repeat the checks in step 4 on the new address. Check certificate renewal before it expires, since Microsoft advises keeping the application reachable and this one scales to zero.

Linking to the demonstration from the static site is a separate change to `web/report.html`. The Worker's policy allows ordinary links, so the Worker itself need not change.

## 8. Update, roll back or remove

Any update, rollback or restart ends all open workspaces. Visitors are told and can start again. Choose a quiet time.

**Update.** Repeat step 2 for the new commit, then the step 3 deployment with the new digest.

**Roll back.** Deploy the previous digest with the same parameters. There is no database to migrate back. Keep a note of each deployed digest.

**Remove only the demonstration.** The resource group also contains the static site, so **do not delete the group**.

```powershell
az containerapp delete -n $App -g $Group
az containerapp env delete -n "$App-env" -g $Group
az monitor log-analytics workspace delete -n "$App-logs" -g $Group
az resource list -g $Group -o table     # the storage account must remain
```

Then remove the two DNS records and the container package.

## If something goes wrong

| Symptom | Likely cause |
| --- | --- |
| Every page answers 403 | The address is missing from `DISTRI_DEMO_ORIGINS` |
| Replica never becomes ready | Read the system log with `az containerapp logs show --type system`. Check that the image is public and built for `linux/amd64` |
| Workspaces often end with "the demonstration service may have restarted" | The replica is being replaced. Check restarts and memory in **Metrics** |
| Visitors are refused although slots are free | Many visitors share one address, or the forwarded address is wrong. Repeat check 5 |
| Setup is much slower than measured | CPU limits on the platform. Lower `capacity` or resize |
