# Hosted demonstration

A container that gives each visitor a private, temporary DistriSuite workspace with fictional data. It runs the same business routes, migrations and PostgreSQL rules as the [local demo](../demo/README.md). It runs on Azure Container Apps. See the [deployment guide](hosted-demo-deployment.md), and [branded hosting](branded-hosting.md) for the public address.

## What a visitor gets

| Choice | Result |
| --- | --- |
| Try Interactive Demo | A populated business with 9,124 sellable and 15 held units |
| Guided Walkthrough | An empty warehouse and six explained steps for INV-PK-001, ending at 928 sellable + 18 held = 946 on site and PKR 20,000 potential exposure |
| Explore Engineering | Links to the architecture, business case, source and release. No workspace is created |

The INV-104 report is also served at `/example`. It needs no workspace, so it can be read when every workspace is in use.

## How it is built

```mermaid
flowchart LR
    V[Visitor browser] -->|HTTPS, session cookie| G[Gateway]
    G -->|starts, then exits| P[Setup process<br>administrative access]
    P --> D1[(PostgreSQL 18<br>visitor A)]
    G -->|signed business token| A[Application process A]
    G -->|signed business token| B[Application process B]
    A -->|application role| D1
    B -->|application role| D2[(PostgreSQL 18<br>visitor B)]
```

Everything runs in one container as one non-root user. Only the gateway's web port is published.

**Why a database server per visitor.** The application checks that its database is named `distrisuite`, that its role is `distrisuite_app`, and that this role lacks setup privileges. PostgreSQL roles belong to a whole server, so workspaces sharing a server would share that login. A small server per visitor keeps every check, migration and lock unchanged, and no query can reach another visitor's rows. The cost is about 90 to 110 MiB of memory and four to five seconds of setup per visitor.

**Setup and serving are separate.** A short-lived process creates the server, runs the migrations and loads the catalogue and sample documents. It then *seals* the server: administrator, migration and setup logins are disabled, their password files are deleted, and connections are limited to the application role. The process that serves visitors starts afterwards with the application login only, and deletes that password file once connected.

**Identity stays on the server.** The browser holds an opaque, HTTP-only, same-site cookie. The gateway stores only its hash, finds the workspace and adds a five-minute token signed with that workspace's own key. A token from one workspace is rejected by every other. Any `Authorization` header sent by a browser is ignored.

**The browser keeps one small note.** The session cookie outlives a workspace, and a restarted service no longer knows how that workspace ended. The page therefore stores the workspace's random identifier and closing time in local storage. The start page explains an ending only when this note exists, then removes it, so the explanation appears once. A normal ending also removes it. A tab can remove only the note of the workspace it knows. If the browser blocks storage, the start page shows no explanation.

**Tabs act only on the workspace they show.** All tabs share the cookie, so the cookie alone cannot tell an old tab from a new one. Pages therefore name their workspace when they end it, replace it or send a business request. The server compares that name with the session's current workspace. On a business request, a missing, repeated or different name is refused with `WORKSPACE_CHANGED`. The old tab then offers to open the current workspace. The name grants no access without the cookie.

## Workspace lifecycle

| Event | Behavior |
| --- | --- |
| Refresh or second tab | Returns to the same workspace |
| Starting the other choice | Asks first, then closes the open workspace permanently. Its slot and the start are reserved before it closes, so another visitor cannot take them. A refused start leaves it open |
| Ending the demonstration | Returns to the start page once the server confirms. Without confirmation, the page says so and offers a retry or a return to the workspace |
| Old tab after a replacement | Cannot end, replace, extend or write to the newer workspace. It offers to open the current one |
| 15 minutes without a business request | Closes. A reminder appears about two minutes before |
| One hour in total | Closes, even if active |
| Lost reply to a posting | The entry stays in the tab. Retrying returns the original document |
| Setup fails or is interrupted | Server and files are removed and the slot is released |
| Every slot in use | A plain message with the INV-104 report as an alternative |
| Application process stops | Only that visitor's session ends |
| Container restarts or scales to zero | All workspaces are lost. A visitor with an unfinished visit sees an explanation. Others see the normal start page |

Access ends before removal begins. Requests already running may finish first. A slot is released only when the server has stopped and its files are gone. If that cannot be confirmed, the slot is quarantined and cleanup is retried every 30 seconds. Workspace identifiers and directories are never reused. If every slot is quarantined, the liveness check fails so the platform restarts the container.

## Limits

Settings use the `DISTRI_DEMO_` prefix. [settings.py](../hosted/settings.py) has the full list.

| Setting | Default |
| --- | --- |
| `CAPACITY` | 4 workspaces, including those being prepared or removed. Setup runs one at a time |
| `IDLE_SECONDS`, `SESSION_SECONDS` | 900 and 3,600. One hour is also the maximum |
| `STARTS_PER_CLIENT`, `STARTS_TOTAL` | 6 and 40 in ten minutes |
| `PROXY_KEY` | Unset. When set, a proxy presenting it supplies the visitor address for start limits |
| `REQUESTS_PER_SECOND`, `REQUEST_BURST` | 20 and 120 per workspace |
| `WRITES_PER_WORKSPACE` | 500 distinct postings. Retries are always accepted |
| Request body | 128 KiB |
| Database work | 4 requests at a time per workspace |

## Measurements

Recorded on 31 December 2026 with Docker Desktop on a 12-thread Windows 11 laptop. Each container ran alone with a CPU and memory limit. Azure hardware will differ, so repeat the check after deployment.

| Measure | 1 vCPU, 2 GiB | 0.5 vCPU, 1 GiB |
| --- | --- | --- |
| Container start to ready | 1.9 s | 4.2 s |
| Guided workspace, alone | 3.9 s | 7.5 s |
| Three populated workspaces requested together | 4.3, 8.9 and 13.0 s | 8.8, 19.6 and 29.2 s |
| Memory, no workspaces | 66 MiB | 66 MiB |
| Memory, one workspace | 157 MiB | 157 MiB |
| Memory, four workspaces | 431 MiB | 431 MiB |
| Memory, four after load | 470 MiB | 471 MiB |
| Peak including file cache | 653 MiB | 653 MiB |
| Disk, one workspace | 38 MB | 38 MB |
| Disk, four after load | 150 MB | 150 MB |
| Request time under load, median and 95th percentile | 85 and 211 ms | 195 and 531 ms |
| Stop with four workspaces open | 2.0 s | 3.8 s |

The load was six simultaneous tabs across three workspaces, each alternating 15 sales with 15 overview reads. The image is 123 MB compressed and 514 MB on disk.

Memory and disk leave ample room at either size. CPU decides how long visitors wait, so the template uses 1 vCPU and 2 GiB. Half of that works if a longer wait is acceptable.

## Check it locally

Build the image and open <http://127.0.0.1:8080/>.

```powershell
docker build --platform linux/amd64 -t distrisuite-demo:local .
docker run --rm --name distrisuite-demo-local --cpus 1 --memory 2g -p 127.0.0.1:8080:8080 distrisuite-demo:local
```

The acceptance checks create uniquely named containers and remove them afterwards. Run `measure` on its own, because other load changes the figures. The `branded` checks add the Cloudflare Worker in its local runtime and need `npm ci` in `infra/cloudflare`.

```powershell
uv run --locked --no-sync python -m integration.container distrisuite-demo:local lifecycle
uv run --locked --no-sync python -m integration.container distrisuite-demo:local browser --chrome "C:\Program Files\Google\Chrome\Application\chrome.exe"
uv run --locked --no-sync python -m integration.container distrisuite-demo:local branded
uv run --locked --no-sync python -m integration.container distrisuite-demo:local branded --chrome "C:\Program Files\Google\Chrome\Application\chrome.exe"
uv run --locked --no-sync python -m integration.container distrisuite-demo:local measure
```

Session, limit and cleanup rules are covered by [offline tests](../tests/test_hosted.py). [Integration tests](../integration/test_hosted.py) use real processes and databases.

## Known limits

- **First start in two tabs at once.** Before the browser has a session, two simultaneous starts can create two workspaces. The browser keeps one, and the other closes after 15 idle minutes.
- **One replica only.** Workspaces live in that container. A second replica could not see them.
- **Isolation inside the container.** Separate databases, credentials, keys and processes keep visitors apart, but all processes share one operating system user. Someone able to run code inside an application process could read other workspaces' files. That is accepted for short-lived fictional data. It would not be for customer records.
- **Limits by network address.** Visitors behind one office address share the start limit. Someone using many addresses can fill all four workspaces.
- **No durability.** Database disk syncing is turned off because the data disappears with the container.
- **Visitor text.** Visitors can type anything into reference fields. It is visible only in their workspace, is not logged and is deleted with it.
- **Not evaluated.** Screen readers, physical phones, long-running operation and behavior on Azure.
