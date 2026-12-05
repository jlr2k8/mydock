# MyDock target state

Phase 0 recommendation for the v2 modernization. This is the architecture to build toward. It is not a claim that the Bash platform already works this way, and it does not authorize a rewrite of project Dockerfiles.

The audience includes someone learning the infrastructure pieces while changing the software. Kubernetes terms are explained at the point they are chosen.

## Goals

- Keep the project hierarchy, Dockerfiles, Compose files, and per-project lifecycle scripts working while the core moves to Python.
- Keep `mydock build|start|stop|push|update <project>` usable. New flags may be added. Existing flag position, after the project name, stays valid.
- Run the same projects under Docker and, later, under a local Kubernetes cluster.
- Build a chosen upstream release on demand, and build "latest" on a schedule, the way `mydock update` does today.
- Record every build: what was requested, what image came out, whether it was pushed, and where the log is.
- Do all of this on Ubuntu/WSL2 with local tools. No AWS account, no hosted Kubernetes, no paid registry.
- Leave the host Docker socket out of Kubernetes build workloads.

## What stays

| Piece | Target |
| --- | --- |
| `projects/<name>/` and `projects/custom/<name>/` | Unchanged layout. Private projects stay untracked. |
| Dockerfiles and Compose files | Still the definition of an image and of a Docker-backed stack. |
| `build.sh` / `start.sh` / `stop.sh` | Remain the project extension point until a project is deliberately ported. Python may shell out to them. |
| `env/.<project>` | Remains the per-project config file. Python reads it as data. |
| `bin/mydock` | Remains the command operators type. It becomes a thin dispatcher onto Python as commands move over. |
| Image chain | `debian` → `apache` → `php8-apache`, with `redis` depending on `debian`. Node stays an independent image. |
| Registry | Docker Hub, or any registry the operator names in `DOCKER_REPO`. The default namespace can stay `joshlrogers/` so current env files keep working. |

`php7-apache` stays resolvable by the CLI. It stays off the default update cascade. Deleting it is a separate decision.

## Shape

```
bin/mydock
  └─ Python package mydock
       ├─ cli            argparse commands, same names as today
       ├─ discover       projects/ and projects/custom/
       ├─ config         env/.<project> read and written as KEY=value
       ├─ releases       upstream version providers, structured results
       ├─ planner        the cascade, driven by a dependency table
       ├─ history        SQLite under var/
       ├─ exec           Docker backend and, later, a Kubernetes backend
       ├─ api            one local HTTP process for submit and status
       └─ metrics        Prometheus metrics inside that same process

projects/*, utilities/*, scripts/cron-update.sh
  └─ unchanged until a milestone explicitly wraps them
```

One Python process owns the CLI, the history database, and, when it is turned on, the HTTP API. Prometheus and Grafana run as local containers because they are existing software, not code this repo should reimplement. They are optional until the milestones that need them. They are not a cluster of microservices written for MyDock.

### Why a backend boundary exists

The CLI needs two ways to run a workload: local Docker, and Kubernetes. That is one interface with two implementations, introduced when the second implementation is real:

```
build_image(spec) -> ImageRef
run(stack) -> None
stop(stack, remove=...) -> None
logs(job_id) -> stream
push(image_ref) -> None
```

`build_image` and `run` are allowed to use different implementations. Building on the host and running in the local cluster is the expected local setup. Hiding Docker and Kubernetes behind a plugin framework, a message bus, or a set of network services would obscure the thing this project is trying to teach.

Project scripts stay above this boundary during the transition. `mydock start laravel10-app-dev` can keep sourcing `start.sh` until a Kubernetes-backed start exists for that project. The Docker backend is then "run the current script" rather than a second implementation of every Compose file.

## Execution

### Docker backend

The Docker backend is the current behavior, called from Python:

- `docker build` for foundation images.
- `docker compose` for stacks that already have Compose files.
- `docker push` for `DOCKER_REPO`.
- The existing proxy, `mynet`, Adminer, and `/etc/hosts` helper until an Ingress replaces the proxy for cluster workloads.

Docker 23 and later invoke BuildKit for `docker build`. The client on this machine is 29.1.3, so host builds are already BuildKit builds. The milestone named "BuildKit" is about using that engine deliberately: recording the image digest, using `docker buildx` when a flag or cache export is required, and giving in-cluster builds a BuildKit daemon of their own. It is not a switch that turns BuildKit on for the first time.

### Local Kubernetes

A Kubernetes cluster is an API server plus worker nodes that run containers. `kubectl` talks to the API. The API stores objects such as Pods, Services, and Jobs. Controllers create the containers those objects describe.

**kind** ("Kubernetes in Docker") runs those nodes as Docker containers on the workstation. It is a real Kubernetes API, small enough for WSL2, and disposable. It is the local stand-in so manifests written here can later move to another cluster. It is not a production installer. Alternatives considered:

| Option | Fit |
| --- | --- |
| kind | Best fit. Runs on the Docker daemon this project already requires. Easy to delete and recreate. The usual teaching cluster. |
| k3d | Also runs k3s inside Docker. A reasonable substitute if kind fights the WSL2 cgroup setup. The manifests stay the same. |
| minikube | Heavier, more environments to choose from. Extra surface for a single Ubuntu/WSL2 machine. |
| k3s on the host, no Docker node wrapper | Fewer layers, and it replaces the "cluster nodes are containers" lesson kind is here to provide. |
| A hosted cluster | Ruled out. Cost, accounts, and network policy would dominate the learning. |

WSL2 needs the Docker daemon that kind will use, cgroup v2 (Ubuntu 24.04 provides this), and enough RAM to run the node containers beside an image build. Compiling Apache or PHP inside a kind node is the wrong default. Those compiles stay on the host BuildKit. The cluster runs the resulting images.

**Pod.** The smallest thing Kubernetes will run. One or more containers that share a network namespace and can share volumes. A MySQL-and-Apache application stack is two Pods, or one Pod with two containers when they must share a filesystem. Prefer two Pods and a Service, matching the current Compose services.

**Service.** A stable DNS name and a way to reach the Pods behind it. Inside the cluster, `laravel-db` is a Service. The current Compose service name `db` plays the same role on `mynet`.

**Ingress.** HTTP routing from a host port to Services, using the `Host` header. This is the cluster replacement for nginx-proxy plus `VIRTUAL_HOST`. An Ingress controller is a normal container in the cluster. It does not watch `/var/run/docker.sock`. The Docker-backed projects keep nginx-proxy until they move.

**Namespace.** A folder inside one cluster. Use one namespace, `mydock`, for local workloads. Extra namespaces per project can wait until two projects actually collide.

**ConfigMap and Secret.** Kubernetes objects for non-secret configuration and for credentials. They replace sourced env files for workloads that run in the cluster. `env/.<project>` stays the workstation copy. The Kubernetes backend renders a Secret from it at deploy time. Database passwords stop living as literals in Compose files when a project is ported, and they stay out of git either way.

**Job.** A Pod that runs until it finishes, then stays in the API as a record of success or failure. A Deployment, by contrast, keeps a Pod running. Image builds and one-shot update runs are Jobs. Long-running application stacks are Deployments.

**CronJob.** An object that creates a Job on a cron schedule. This is the cluster form of `scripts/cron-update.sh`. The host crontab can keep calling `mydock update` until the CronJob has produced the same plan and the same images. Both may exist during the overlap. The Bash script is not removed in that milestone.

### Getting images into kind

kind nodes have their own container runtime. An image built by the host Docker daemon is invisible inside the cluster until it is loaded:

```bash
kind load docker-image joshlrogers/debian:2.4-example --name mydock
```

`kind load` streams the image into the node. It does not mount the host socket into a workload. That is the default path for local runs.

### Building inside the cluster

A later milestone can run BuildKit in the cluster so a CronJob builds without a human logged into the workstation. BuildKit's daemon (`buildkitd`) is a Deployment with its own disk. A Job submits a build to it over BuildKit's API. The Job does not receive `/var/run/docker.sock`.

Mounting the host socket into that Job would make the Pod equivalent to root on the workstation. The current proxy does mount the socket, because nginx-proxy's design requires the Docker API. That exception stays on the Docker backend's proxy container. It is not a template for build Jobs.

kaniko and buildah can also build without the socket. BuildKit is the better default because the host path is already BuildKit, so cache and Dockerfile behavior stay aligned. Revisit kaniko only if running a BuildKit daemon in kind proves disproportionate.

## Releases and image tags

Today every build moves `:latest`. v2 records the upstream version and tags it.

```
joshlrogers/apache:2.4.67
joshlrogers/apache:latest     # alias, updated only when the build asked for latest
```

A **release** is a discovered upstream version: project, component (`apache`, `openssl`, `php`, …), version string, source URL, and the time it was seen. Discovery providers are the existing endpoints (Apache `CHANGES_2.4`, the PHP release JSON, GitHub releases, the Node tag digest), returning data instead of mutating a Dockerfile.

A **build** is one attempt: id, project, the release or version requested for each component, the git commit of the MyDock tree if the tree is clean, image id, digest, tags, log path, trigger (`manual` or `schedule`), status, start time, and finish time.

`mydock update` keeps meaning "if upstream latest moved, rebuild in dependency order". `mydock build apache --apache 2.4.66` is the new capability: build that release and tag it, without rewriting the Dockerfile's default. Dockerfile `ENV` edits can remain on the Bash path until the Python planner is the only writer. The Python path should pass versions as build args and as tags, and leave the worktree clean.

The dependency table moves out of the `if` ladder into data:

```
debian: []
apache: [debian]
php8-apache: [apache]
redis: [debian]
node: []
```

Application projects are absent from this table on purpose. They rebuild when the operator starts them, as they do now. A later explicit "rebuild dependents" can include them once image digests are recorded and a parent digest change is visible.

## History, API, metrics, dashboards, logs

### SQLite

`var/mydock.sqlite` stores releases and builds. One writer, the Python process, matches SQLite's strength. Postgres is the alternative if several hosts need to share history. They do not. A database server would be a second thing to run for no current requirement.

`var/logs/` stays the log directory. Each build row points at its log file. The current `update-YYYYMMDD.log` and `build-<project>-<timestamp>.log` names keep being written so existing tail habits work.

### HTTP API

One process, started with `mydock serve`, bound to `127.0.0.1`.

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/projects` | Discovered projects and the dependency table. |
| `GET` | `/releases?project=apache` | Versions the providers have seen. |
| `POST` | `/builds` | Body selects project and component versions. Creates a build row and starts the work. |
| `GET` | `/builds` and `/builds/{id}` | Status, digest, log pointer. |
| `GET` | `/metrics` | Prometheus text. |

FastAPI is the library to use when this process is introduced. It produces an OpenAPI document, which gives Grafana and a human a contract to read. Flask would also serve the routes and would leave the schema as a separate document. The stdlib HTTP server would avoid a dependency and would cost more code once request validation matters. The CLI milestone should not depend on FastAPI. The API milestone may.

The server and the CLI share the Python package. A build submitted over HTTP calls the same function as `mydock build`.

### Prometheus

Prometheus scrapes HTTP endpoints on an interval and stores numeric time series. It does not store build logs. The API process exposes counters and histograms with `prometheus_client`:

- builds started, finished, failed, labelled by project and trigger
- build duration
- upstream fetch failures, labelled by provider
- update-plan outcomes
- a gauge of builds currently running

Prometheus itself runs as one container, scraping `host.docker.internal` or the WSL host address of `mydock serve`. Running Prometheus inside kind is equivalent once the API is reachable from the cluster. One Prometheus is enough. A second monitoring stack is not part of the target.

### Grafana

Grafana reads Prometheus and draws dashboards. It can also read SQLite through a plugin, or call the HTTP API through the Infinity datasource.

Grafana is a good surface for durations, success rate, "what is running", and a table of recent builds. It is a poor place to be the only control that submits a build. Stock panels are read-only. Some Grafana versions can attach a button that calls an HTTP endpoint. That feature moves between versions and datasources, and it is a frustrating thing to discover by accident.

Target split:

- Grafana shows the Prometheus metrics and a build-history table.
- Build submission is `POST /builds`, available to `curl` and to a small HTML form served by `mydock serve` on the same port.
- The dashboard links to that form and to `/builds/{id}`. If the installed Grafana supports an API button, the button calls the same endpoint. The form still exists, so submission does not depend on a plugin.

This keeps the "interactive dashboard" goal and avoids a second web application with its own backend.

### Logging

Python logs as JSON lines to stderr and to `var/logs/mydock.log`: timestamp, level, logger, message, build id when one exists. Build output continues to be captured in the per-build log file.

For Kubernetes Jobs, the API reads container output through the Kubernetes API (the same data `kubectl logs` shows) and writes it to the same per-build file. The history row is then identical for a host build and a cluster build.

Loki is Grafana's log database. It is the right tool when the question becomes "search across many pods for a string". Until then it is a third service (Loki plus an agent) in front of a problem the build log files already solve. Leave Loki out of the default stack. The roadmap's logging milestone is the JSON log, the build log capture, and the Kubernetes API follow. Loki is the documented alternative if file capture proves insufficient.

## CLI compatibility

`bin/mydock` stays a Bash script so the crontab and muscle memory do not change. Its long-term body is: if the Python package handles this command, exec Python; otherwise source the existing command script.

Python uses `argparse` with no CLI framework. The command set is five verbs. Typer would improve help text and shell completion, and it is a reasonable later swap. It is not needed to prove the port.

Compatibility rules:

- `mydock update --check|--push|--quiet` and the `MYDOCK_UPDATE_*` variables keep their meaning.
- `mydock <command> <project> [flags]` keeps that order. `-c`, `-i`, and `-v` keep working for projects whose scripts implement them.
- Missing project and unknown command still exit non-zero and print the same kind of list.
- `MYDOCK_NONINTERACTIVE=1` never prompts.
- New verbs (`serve`, `releases`, `builds`) are additive.

Known sharp edges (unreachable `build -h`, empty `PROJECT_LOCAL_DOMAIN`, `build` ignoring a custom directory that has no `projects/` alias) get a characterization test that names the current behavior. Fixes are separate, deliberate commits after the Python path exists, so a fix is visible in review. The target is the repaired behavior. The migration does not lock the bug in as the contract.

Env files gain a Python parser that accepts the current `KEY='value'` and `KEY=value` lines and writes them back in the same style. Sourcing them in Bash remains valid during the overlap. The Python parser does not execute them.

## Configuration and security baseline

Local-only defaults:

- API listens on `127.0.0.1`.
- kind cluster named `mydock`, deleted with `kind delete cluster`.
- No host Docker socket on build Pods.
- Registry credentials stay in the Docker config or a Kubernetes Secret created from the local login. They are not written into the repo.
- Example Compose files may keep their current passwords until those projects are ported. Ported manifests take the password from `env/.<project>` or a Secret.
- `privileged: true` is not carried into Kubernetes manifests. A database Pod does not need it.

## Decisions

| # | Decision | Alternatives considered |
| --- | --- | --- |
| D1 | Python 3.12 package, stdlib `argparse` for the CLI. Bash entry point remains. | Typer or Click now. Rejected for the first CLI milestone to keep it dependency-free. Rewriting the entry point in Python immediately. Rejected because cron and `PATH` symlinks point at `bin/mydock`. |
| D2 | Project directories and lifecycle scripts remain the extension API. Python shells out until a command is ported. | A YAML-only project format. Rejected. It would fork every existing project before the core works. |
| D3 | One small execution interface, two backends, introduced with the Kubernetes backend. Docker comes first and may be direct calls. | A plugin system. Rejected as an abstraction with one implementation. |
| D4 | Host BuildKit builds images. kind runs them. `kind load` publishes images into the cluster. In-cluster BuildKit is a later, socket-free builder. | Mounting `docker.sock` into build Jobs. Rejected by the project constraints. Compiling Apache and PHP inside kind. Rejected as the slow, fragile path. |
| D5 | kind is the local cluster. | k3d is the fallback if WSL2 blocks kind. minikube and hosted clusters are out. |
| D6 | SQLite at `var/mydock.sqlite` for releases and builds. | Postgres. Rejected until more than one writer exists. |
| D7 | Version tags plus a `:latest` alias when the request was "latest". | Replacing `:latest` immediately. Rejected until callers and Compose files use the version tag. |
| D8 | Dependency data replaces the update `if` ladder. `mydock update` still means "latest, in order". | Keeping the ladder in Python. Rejected. It is the part that cannot describe a new image without a code change. |
| D9 | FastAPI in the same process as the CLI library, localhost only, added at the API milestone. | A separate API service. Rejected. A second deployable doubles the operations surface for one user. |
| D10 | Prometheus container plus Grafana container. Metrics come from the Python process. | A custom charting UI. Rejected. Grafana is the stated goal and already exists. A SaaS metrics vendor. Rejected. |
| D11 | Grafana observes and links to the API. A page on `mydock serve` submits builds. | Grafana as the only control plane. Rejected because submission buttons are version-specific and easy to get wrong. A separate frontend project. Rejected. |
| D12 | JSON logs and per-build files. Kubernetes Job logs are copied through the Kubernetes API into those files. | Loki now. Deferred until log search across pods is a real need. |
| D13 | nginx-proxy remains for Docker-backed projects. Ingress replaces it for cluster workloads. | Porting every project onto Ingress before the Docker path is tested. Rejected. |
| D14 | Characterization tests record current behavior before the port, and they are the merge gate for each later milestone. | Porting from memory of the README. The README and the scripts disagree in several places recorded in `current-state.md`. |

## Explicitly out of scope

- Rewriting Dockerfiles onto distribution packages, or replacing the PCRE 1 workaround, until a milestone is dedicated to image content and has a successful build as evidence.
- Deleting Bash scripts. A script goes away only after the Python command has passed that script's characterization tests and the project extension point has a replacement.
- Moving or renaming `projects/*`.
- Multi-cluster, multi-user auth, or a public dashboard.
- Building inside Kubernetes by talking to the host Docker daemon.
