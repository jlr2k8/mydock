# MyDock v2 migration roadmap

Work lands on `feature/mydock-v2` or on branches cut from it. `main` is not modified by these milestones. Nothing is pushed until it has been reviewed. Each milestone leaves the Bash scripts in place and leaves `projects/` where it is.

The order matches the twelve deliverables from the phase plan. Later items depend on earlier ones. Dates are not assigned. A milestone is done when its exit criteria hold on this Ubuntu/WSL2 machine.

Read `current-state.md` for how the system behaves today and `target-state.md` for the decisions behind this order. In particular: host BuildKit builds images, kind runs workloads, SQLite stores history, and Grafana observes a single local API process.

## How to use this roadmap

- One milestone is one reviewable change. Resist starting the Kubernetes cluster before the current CLI has tests.
- A milestone may shell out to today's Bash. That is the migration mechanism, not a shortcut to delete.
- Characterization tests use saved HTTP responses. They do not scrape Apache, PHP, or GitHub on every run.
- Image compiles (Debian, Apache, PHP) are slow. Tests that need a real `docker build` are marked separately and run on demand. Unit and planner tests run by default.

## Milestone 1 — Existing behavior and compatibility testing

**Outcome.** A test suite that describes the Bash CLI closely enough that a Python port can be judged against it. No production behavior changes.

**Scope.**

- Invoke `bin/mydock` in a temporary `HOME`/`MYDOCK_ROOT` fixture so real `env/` and `var/` are untouched.
- Cases:
  - no args, unknown command, unknown project, `update` without a project
  - project discovery, including a fixture private project under `projects/custom`, and the current rule that `build` looks only at `projects/<name>/build.sh`
  - `update --check` with mocked `curl` responses: no change, Debian pin drift, cascade onto Apache and php8-apache and Redis, Node digest change, first-run suppression when `var/update-state` is missing
  - `--check` does not call `docker build`
  - env file create and `setEnvItem` round-trip, including a value that contains spaces
  - non-interactive update fails cleanly when `DOCKER_REPO` has no default, instead of blocking on `read`
  - stop-script argument handoff: `mydock stop <project> -c` reaches the project script's `getopts`
- Record, in the test name or a comment, the behaviors that are bugs today (unreachable `mydock build -h`, state-file overwrite of Debian pins, bare `exit` in the Apache build script). The test asserts the current process output so a port does not change it by accident. A later milestone may change the assertion when it fixes the bug on purpose.
- Add shellcheck in CI-less form: `shellcheck` run locally over `bin/` and `scripts/cron-update.sh`, report-only at first if the current scripts fail it. Do not restyle scripts in this milestone.
- Optional live test, gated off by default: `docker compose config` for one public project with fixture env vars, to record volume and image names under Compose 2.40. This confirms or retires the `<project>_db` / `<project>_data` assumption in the stop scripts.

**Technology.** `pytest` running the Bash scripts as subprocesses. pytest is the same runner later milestones use for Python. `bats` would be a second test culture for a suite that is about to grow Python. No new runtime dependency beyond pytest.

**Exit criteria.** `pytest` passes without Docker and without the network. The cascade table in `current-state.md` has a test for each row.

**Risks.** Tests that source the real scripts can call `sudo` or `docker` if they wander into `start.sh`. Keep those tests pointed at `update --check` and at discovery, with `PATH` scrubbed so `docker` is a fake that records its arguments and fails if called.

## Milestone 2 — Python CLI and orchestration core

**Outcome.** `bin/mydock` execs a Python package for the commands that have been ported. Port discovery, env files, the update planner, and `update --check` first. `build`, `start`, `stop`, and `push` exec the existing Bash command scripts, unchanged.

**Scope.**

- Package layout as in `target-state.md`, stdlib only (`argparse`, `pathlib`, `subprocess`, `urllib` or still the system `curl` behind a fakeable function).
- `bin/mydock` gains a branch: Python for `update` when `MYDOCK_PYTHON=1`, Bash otherwise, so the two implementations can be compared on the same tree. The default flips to Python when the tests pass, and the env var remains as an escape back to Bash.
- The planner reads a dependency table. Given the same fixture responses as milestone 1, it prints the same rebuild plan as today's `reportUpdateStatus`.
- Python reads `env/.<project>` without sourcing it. Writing a key produces a file the Bash `getEnv` can still source.
- Version providers return structured releases. The Bash HTML and JSON endpoints stay the sources. The Python code parses saved fixtures in tests and the live endpoints only when the operator runs a check.

**Technology.** Python 3.12 and argparse. Typer is an option after the command surface is stable, not before. See decision D1.

**Exit criteria.** Milestone 1 tests pass against Bash and against `MYDOCK_PYTHON=1` for `update --check` and for discovery. `mydock build debian` still runs `projects/debian/build.sh`.

**Risks.** A "small" Python rewrite of `start.sh` in this milestone would fork proxy and hosts behavior before it is tested. Do not port `start` here.

## Milestone 3 — Local Docker execution backend

**Outcome.** Python can build, start, stop, and push by driving Docker, while project scripts still run for anything not yet described in code.

**Scope.**

- `build` for the five update projects: resolve `DOCKER_REPO`, run `docker build` with the same context path and the same build args the Bash scripts pass (Apache version, PHP version, Redis version).
- Capture the image id from `docker build` and the digest from `docker image inspect`.
- `push` calls `docker push` on that ref.
- `start` and `stop` for foundation projects shell out to the existing project scripts. Reimplementing Compose in Python buys nothing while the scripts are the extension API.
- App projects (`laravel10-app-dev`, `local-php-app-example`) stay on their `start.sh` / `stop.sh`.
- Fix, as their own commits with tests updated in the same commit:
  - `php8-apache` and `php7-apache` `addHost` should receive the domain the operator typed (`PROJECT_DOMAIN`).
  - `build` should look at `projects/custom/<name>/build.sh` when `projects/<name>/build.sh` is absent, matching `start`.

**Technology.** Docker CLI and BuildKit, already what `docker build` uses on Docker 29. Shell out to the CLI rather than adopting `docker-py`. The CLI is what the Bash uses, so traces match, and it avoids a client library that drifts from the daemon.

**Exit criteria.** A dry-run mode prints the `docker build` argv for `debian` and `apache` and matches the Bash argv apart from intentional fixes. One real `mydock build debian` is run once, by hand, and the image id is recorded in the milestone notes. Full Apache and PHP compiles are not required to merge.

**Risks.** Parent-image cache. Rebuilding `debian` must change the image id that a later `apache` build uses as `FROM`. Confirm with `docker image inspect` before and after, once, so the cascade is known to invalidate BuildKit cache.

## Milestone 4 — Local Kubernetes cluster using kind

**Outcome.** A reproducible local cluster and a documented way to run one existing image inside it. Application Compose stacks stay on Docker.

**Concepts, in the order they show up.**

- **kind** runs a Kubernetes node as a Docker container. Creating the cluster does not deploy MyDock projects.
- A **Pod** runs the container. A **Service** gives it a DNS name inside the cluster. A **Namespace** (`mydock`) keeps these objects together so `kind delete cluster --name mydock` is the reset button.
- **kubectl** is the CLI for the Kubernetes API. The Python backend will call the same API later. This milestone uses kubectl so the objects are visible and understandable.

**Scope.**

- `scripts/kind-up.sh` (or `mydock cluster up`) creates a cluster named `mydock` with a pinned kind node image, a port mapping for an Ingress later, and enough memory noted in the script's comments for WSL2.
- `mydock cluster down` deletes that cluster.
- Document WSL2 prerequisites: Docker daemon running, cgroup v2, `kubectl` and `kind` installed locally. No cloud config.
- Load one already-built local image with `kind load docker-image` and run it as a Pod. `debian` or `redis` is enough. Do not compile inside the node.
- Confirm the Pod does not mount `/var/run/docker.sock`.

**Technology.** kind. If kind cannot start on this WSL2 kernel, record the error and try k3d before changing the rest of the roadmap. The Pod and Service manifests should not care which one won.

**Exit criteria.** From a clean shell: create cluster, load image, Pod reaches Running, delete cluster, Docker-backed `mydock start` is unaffected because it was not pointed at the cluster.

**Risks.** kind-inside-WSL2 fails when Docker is only the Windows Docker Desktop engine and the WSL socket is missing. The milestone's job is to get one working local cluster, not to abstract over a failure. Write down the daemon that worked.

## Milestone 5 — Kubernetes Jobs and CronJobs

**Outcome.** A one-shot update check, and later a build, can run as a Job. The weekly schedule can run as a CronJob. Host cron keeps working.

**Concepts.**

- A **Job** runs a Pod to completion and keeps the success or failure. That is the right object for "build apache" and for "check upstream versions". A Deployment would restart the container forever, which is what the application stacks need and what a build does not.
- A **CronJob** stores a cron expression and creates a Job each time it fires. `successfulJobsHistoryLimit` and `failedJobsHistoryLimit` keep a few old Jobs so a failed Sunday run is still visible on Monday.
- The Job's container is the MyDock Python image (a thin image that contains the package and `curl`/`jq`), not the Apache build container. In this milestone the Job may run `update --check` only, which needs network access to the upstream version URLs and needs no Docker socket.

**Scope.**

- Manifests for a manual Job: `mydock update --check`, writing its report to stdout.
- A CronJob with the same command, schedule matching the README's weekly example, suspended by default so it does not fire until the operator unsuspends it.
- The Python process records the Job name on the history row once milestone 7 exists. Until then, `kubectl logs job/<name>` is the log.
- Do not mount the host Docker socket. The Job's ServiceAccount gets only the rights it needs. A version-check Job needs no Kubernetes write access.

**Technology.** Stock Job and CronJob resources. No extra controller.

**Exit criteria.** `kubectl create job --from=cronjob/...` runs `--check` to completion inside the cluster. A forced failure (bad URL fixture) leaves a failed Job that is still listable. `scripts/cron-update.sh` still runs on the host.

**Risks.** A CronJob that triggers a full PHP compile inside the cluster will time out and teach the wrong lesson. Keep compiles on the host until milestone 6 says otherwise.

## Milestone 6 — Container image builds using BuildKit

**Outcome.** Image builds report a digest, can be repeated for a chosen version, and have a socket-free in-cluster path designed, even if the first implementation is still the host daemon.

**Scope.**

- Host path: `docker buildx build` with `--load` for local use, tagging `joshlrogers/<project>:<version>` and updating `:latest` only when the request was latest. Pass Apache and PHP versions as build args, as today.
- Record build args, image id, and `RepoDigests` on the build row.
- Prove cache behavior: second build of an unchanged Debian Dockerfile is a cache hit; a changed `FROM` parent is not.
- In-cluster path, behind an explicit flag `mydock build --in-cluster`, not the default: a `buildkitd` Deployment in the `mydock` namespace, a Job that submits the Dockerfile context to it, output image stored in kind's container store or exported as a tarball. The Job spec must not contain `docker.sock`.
- Default for normal `mydock build` remains the host daemon, followed by `kind load` when the operator asked to run the image in the cluster.

**Technology.** BuildKit via the Docker CLI (`buildx`) on the host, and upstream BuildKit's daemon if the in-cluster flag is implemented in this milestone. kaniko is the fallback only if `buildkitd` in kind is not worth the time. Write down which one was tried.

**Exit criteria.** Host build of `debian` produces a digest recorded by the CLI. A manifest review shows the in-cluster builder, if present, has no socket mount. The default command still builds on the host.

**Risks.** In-cluster builds of Apache and PHP need a large disk and a long deadline (`activeDeadlineSeconds`). Set the deadline honestly. Prefer a tiny Dockerfile as the in-cluster smoke test, and keep the real compile on the host.

## Milestone 7 — Build history and release metadata

**Outcome.** Every Python-driven build and every update check writes a row. Releases discovered from upstream can be listed and selected.

**Scope.**

- SQLite schema: `releases`, `builds`, `build_components` (the version requested for each of apache, php, openssl, curl, pcre, redis, node).
- `mydock releases refresh` fills `releases` from the providers.
- `mydock build apache --apache 2.4.67` selects a row (or an explicit version string) and tags that version.
- `mydock update` records a build per project it actually builds, with `trigger=schedule` when `MYDOCK_UPDATE_QUIET` or a `--trigger` flag says so.
- Bash-only invocations that bypass Python will not write rows. Once `bin/mydock` defaults to Python, the gap closes. Do not parse old free-form logs to backfill, beyond a note that pre-v2 logs remain in `var/logs/`.

**Technology.** SQLite in the stdlib (`sqlite3`). Alembic is unnecessary for a single local file at this size. A `schema.sql` applied on open is enough.

**Exit criteria.** After a mocked `--check` and a dry-run build, the database shows the plan and the requested versions. A second machine, or a fresh `var/`, starts from an empty database and creates the schema itself. `var/*.sqlite` is gitignored.

**Risks.** Writing the database from both a host process and a Job without a shared volume splits history in two. Pick one writer for this milestone: the host process. The Job runs the check and prints JSON; the host records it. Revisit when the API is the single writer.

## Milestone 8 — REST API for build submission and status

**Outcome.** `mydock serve` on `127.0.0.1` submits a build and reports status, using the same functions as the CLI.

**Scope.**

- Routes from `target-state.md`: projects, releases, create build, get build, list builds.
- Create-build accepts a project and a map of component versions. Omitted components mean "whatever the current Dockerfile and state file already pin", which is today's build behavior.
- Status values: `queued`, `running`, `succeeded`, `failed`.
- One build runs at a time in this milestone. A second `POST` while one is running returns a conflict. That replaces the missing cron lock with a simple rule.
- A single HTML page: pick a project, pick a version from `/releases`, submit, poll status, link to the log. This is the control the dashboard will point at.

**Technology.** FastAPI and uvicorn, added in this milestone, in the same process. See decision D9. Bind address defaults to `127.0.0.1`. There is no authentication beyond "the port is not reachable off the machine". If the port is later published on the LAN, authentication becomes required before that change. Do not publish it in this milestone.

**Exit criteria.** `curl` can submit a dry-run build and read it back. The page can submit the same payload. A build started from the CLI is visible to `GET /builds`.

**Risks.** Running the build inside the request handler ties up the server. Start the build in a background thread or a subprocess and return the id immediately. Keep the worker count at one so SQLite has one writer.

## Milestone 9 — Prometheus metrics

**Outcome.** The API process exposes metrics. One local Prometheus scrapes them.

**Scope.**

- Counters and histograms listed in `target-state.md`.
- A Prometheus container, config in `utilities/prometheus/`, scrape target pointing at the WSL host. Keep this Compose file independent of project `mynet` so metrics do not depend on the nginx-proxy.
- No application-level tracing, no per-container scrapes of Apache or MySQL. Those can be added when a project is ported onto Kubernetes and someone wants its process metrics. They are a different question from "did the build succeed".

**Technology.** `prometheus_client` in-process. The Prometheus server is the upstream image, pinned. See decision D10.

**Exit criteria.** After a dry-run build, `curl localhost:<api>/metrics` shows the counter increment, and Prometheus' targets page shows the scrape as up.

**Risks.** High-cardinality labels (a label for every build id, or every git commit) will hurt Prometheus. Label by project and trigger only. Put the build id in the log and the database, not in the metric labels.

## Milestone 10 — Grafana dashboards and interactive build controls

**Outcome.** A local Grafana shows build rate, duration, and recent failures, and a person can start a build from the machine without SSHing into a shell history.

**Scope.**

- Grafana container, provisioned datasource (Prometheus) and a dashboard JSON in `utilities/grafana/` so the dashboard is not click-ops that dies with the container.
- Panels: builds per project, success vs failure, duration, last scrape health, a table or link list of recent builds from the API (Infinity datasource, or a generated JSON panel).
- Each row links to `http://127.0.0.1:<api>/builds/<id>` and to the submit page.
- If the Grafana version in the pin supports a button that `POST`s to the API, add one button that starts `update --check` or a build of a selected project. The submit page remains, and the dashboard text says so.
- Document, in the dashboard's description panel, what a Job, a metric, and a log each are. This is a learning project. The dashboard should teach the objects it shows.

**Technology.** Upstream Grafana image, pinned, provisioning from files. No Grafana Cloud.

**Exit criteria.** `mydock observe up` (or a small Compose file) starts Prometheus and Grafana. Opening the dashboard after milestone 9's scrape shows data. Submitting a build from the HTML page changes the dashboard on the next scrape. A browser pass covers: open dashboard, follow the link, submit a dry-run build, see the new row.

**Risks.** Interactive Grafana controls vary by version. Do not block the milestone on a button. The link plus the form meets the goal.

## Milestone 11 — Centralized logging

**Outcome.** A build's full output is reachable from the history row, whether it ran on the host or as a Job.

**Scope.**

- JSON logs from the Python process, one line per event, to stderr and `var/logs/mydock.log`.
- Host builds keep writing `var/logs/build-<project>-<timestamp>.log`, and the build row stores that path. The API can return the tail.
- For a Job, the API calls the Kubernetes API to read the Pod log and stores the same kind of file. `kubectl logs` remains available as a direct view.
- Correlate lines with the build id.
- Do not deploy Loki in the default path. Add a short appendix in this milestone's notes describing Loki and an agent (Grafana Alloy) as the upgrade when searching across Pods becomes necessary, and what extra containers that would add.

**Technology.** stdlib `logging` with a JSON formatter. The Kubernetes Python client, or `kubectl logs` subprocess, for Job output. Prefer the official client once Jobs exist, because the API already depends on cluster credentials (`~/.kube/config` that kind wrote).

**Exit criteria.** A host dry-run and a cluster `--check` Job both produce a file that `GET /builds/{id}` points at. The file contains the build id. No extra log database is running.

**Risks.** Job logs disappear when the Job is garbage-collected. Copy the log into `var/logs/` when the Job completes, before lowering `ttlSecondsAfterFinished`. The database should not be the only copy, and the cluster should not be the only copy.

## Milestone 12 — Comparative performance and reliability benchmarks

**Outcome.** A written comparison of the Bash path and the Python path, and of host builds versus a kind Job, using this workstation.

**Scope.** Measure things that can actually differ. Compiling PHP dominates wall time and will look the same under both orchestrators. Say that in the report so the numbers are read correctly.

| Measurement | Why |
| --- | --- |
| Process overhead of `update --check` with mocked upstreams, Bash vs Python, repeated | Shows orchestration cost, which should be small. |
| `update --check` against live upstreams: failure rate over a week of manual runs, which provider failed | Scrapers are the fragile part. |
| Host `docker build` of `debian`: cold and warm BuildKit cache | Baseline for image build time. |
| Time from CronJob fire to Job Pod running, in kind | Kubernetes startup overhead, separate from compile time. |
| Overlapping run behavior: second update while the first holds the single-build lock | Reliability. Bash cron has no lock. The API milestone adds one. |
| Restart the kind node during a `--check` Job and record what the Job status becomes | Failure visibility. |

**Technology.** A script under `docs/architecture/benchmarks/` or `scripts/bench-update.sh` that writes a markdown table into `var/` (gitignored) and a committed summary only when the operator wants the numbers in git. Keep raw logs out of the repo.

**Exit criteria.** A short report in `docs/architecture/benchmarks/results.md` with the date, machine (WSL2), Docker and kind versions, and the table above. Decisions D4 and D12 are confirmed or revised based on the numbers. If in-cluster compile is dramatically worse, the report says the default remains host BuildKit, which is already the target.

**Risks.** Benchmarking full Apache and PHP compiles will take hours and wear out attention. One cold Debian build plus warm cache is enough evidence for image-build cost. Do not block the report on a PHP compile unless the Debian numbers surprise you.

## Recommended first implementation milestone

Start with **milestone 1, the compatibility suite**, and stop there for the first review after Phase 0.

That milestone changes no runtime behavior, so it cannot strand the workstation's images or the cron job. It forces the awkward facts in `current-state.md` into assertions: cascade rules, first-run suppression, custom-project discovery, and the flag handoff. Milestone 2 is the first code that takes over a command, and it should not start until those assertions exist. The Python planner is otherwise a rewrite from the README, and the README is smoother than the scripts.

Practical first PR, after this documentation:

1. `pytest` plus fixtures of the upstream responses.
2. Subprocess tests against `bin/mydock update --check`.
3. A note in the test module listing the bugs that the assertions currently freeze, with the milestone that is allowed to change them (milestone 3 for the `addHost` domain bug and the custom `build` lookup).

Leave kind, Grafana, and FastAPI out of that PR. They are real work, and they are easier to learn once a failing Python port has a test to fail against.

## Cross-cutting risks

| Risk | Where it is handled |
| --- | --- |
| Porting from the README and missing a script quirk | Milestone 1 freezes observed behavior. |
| Two writers of Dockerfile pins (Bash `sed` and Python) | Python becomes the only `update` implementation before it edits files. Until then, `--check` does not write. Versioned tags reduce the need to edit pins at all. |
| `projects/custom` gitlink and the absolute `gaseous` symlink | Do not "fix" by vendoring private projects. Document that a fresh clone has an empty custom slot. A future cleanup can replace the gitlink with an untracked directory and replace the absolute symlink with discovery of `projects/custom/gaseous`. That cleanup is outside the twelve milestones and needs its own review. |
| nginx-proxy's Docker socket copied into a build Job | Milestones 4–6 call this out as a review check. The proxy may keep the mount on the Docker backend. |
| WSL2 Docker socket, cgroup, and memory | Milestone 4 is the spike. Do not design around a cluster that has not booted. |
| Upstream HTML scrapes changing | Providers isolate the parser. Fixtures keep tests stable. Metrics count fetch failures. |
| PCRE 1 versus PCRE2, and the Apache purge typo | Image-content bugs. Leave them until a dedicated image-build review with a real `docker build`. The Python port should pass the same build args and context, typos included, until that review. |
| Example database passwords and `privileged: true` | Stay in the Compose files while those projects are Docker-backed. Kubernetes manifests for a ported project must not copy `privileged`. |
| Overlapping cron runs | Single-flight rule at the API in milestone 8. Host cron should call the CLI that honors the same lock once the Python update path is the default. |
| Scope growth into a platform | Decisions D3, D9, D11, and D12. One Python process, two off-the-shelf observability containers, kind as the cluster. No message bus, no separate worker service, no Loki until the logs milestone's appendix is accepted in a later review. |

## Suggested review checkpoints

| After | Review question |
| --- | --- |
| This Phase 0 branch | Are the preserve-list and the twelve-milestone order acceptable? |
| Milestone 1 | Do the tests describe the workstation's real CLI, including the bugs we intend to keep visible? |
| Milestone 2 | Is Bash still one env var away, and does `--check` match? |
| Milestone 4 | Did kind come up on WSL2, and what was the workaround if it did not? |
| Milestone 6 | Is the default build still the host, with no socket on the Job? |
| Milestone 10 | Can a person see a build and start one without reading these documents? |
