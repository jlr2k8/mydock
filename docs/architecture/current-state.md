# MyDock current state

Audit date: 2026-12-05. Baseline: `main` at `87e8d3c` (`gh login`), which matches `origin/main`. This document describes the repository as it runs today. Phase 0 changes no application code.

The local environment observed during the audit is Ubuntu on WSL2 (`Linux 6.6.87.2-microsoft-standard-WSL2`), Bash 5.2.21, Python 3.12.3, jq, Docker client 29.1.3, Docker Compose 2.40.3, and a `docker-compose` v1 binary still on `PATH`. `kind` and `kubectl` are not installed. The Docker daemon socket was not reachable from the audit process, so no live containers were inspected.

## What MyDock is

MyDock is a Bash process that discovers a project directory, sources a gitignored env file, and sources that project's lifecycle script. The script calls `docker` and `docker compose`. Shared helpers for env files, a reverse proxy, `/etc/hosts`, and Adminer live in the same shell process.

There is a second, newer path: `mydock update` checks upstream release metadata, rebuilds a fixed chain of base images, writes logs under `var/logs/`, and can push those images. A cron wrapper calls that path non-interactively.

The original idea of publishing many versioned images, and of choosing which upstream release to build, is only partly present. Builds tag one moving image name per project. Apache and PHP resolve "whatever upstream calls latest" at build time. Nothing in the tree schedules a build of a chosen older release.

## Repository map

| Path | Role |
| --- | --- |
| `bin/mydock` | CLI entry point. Discovers commands and projects, loads helpers, sources the command script. |
| `bin/commands/*.sh` | `build`, `start`, `stop`, `push`, `update`. A command exists when the file is executable. |
| `bin/inc/*.sh` | Shared functions, sourced into the CLI process on every invocation. |
| `projects/<name>/` | Public project: Dockerfile, `docker-compose.yml`, and lifecycle scripts. |
| `projects/custom/<name>/` | Private projects. Gitignored. `projects/custom` itself is committed as a gitlink. |
| `env/.<project>` | Gitignored shell files. Created on first use and sourced into the CLI. |
| `utilities/proxy/` | Shared nginx-proxy container (`jwilder/nginx-proxy:1.5`). |
| `utilities/adminer/` | Shared Adminer container, published on host port 8080. |
| `scripts/cron-update.sh` | Cron wrapper around `mydock update`. |
| `scripts/github-login.sh` | WSL helper for `gh auth login`. Outside the container workflow. |
| `var/update-state` | Gitignored shell assignments recording the last version check. |
| `var/logs/` | Gitignored update and build logs. |
| `ssl/` | Empty directory. Certs are expected from a host path, not from this tree. |

`.gitignore` excludes `/env/.*`, `/projects/custom/*`, and `/var/*`. There is no `tests/` directory, no CI workflow, no Makefile, and no shellcheck configuration. The only shellcheck directives are two inline `SC1090` disables around sourcing env and project files.

Public projects tracked as normal trees: `apache`, `debian`, `laravel10-app-dev`, `local-php-app-example`, `node`, `php7-apache`, `php8-apache`, `redis`.

Two tracked names are special:

- `projects/custom` is mode `160000` (a gitlink) at commit `32f9f99176451cfae8f8a9a8daa96d16e663e9fc`. There is no `.gitmodules`. A fresh clone does not check out the private tree. The gitignore then hides whatever is placed there later. Commit messages (`adjust gitignore to not include subproject of projects/custom`, `subproject commit?`) show the intent: keep private projects out of this repo. The gitlink is an accidental recording of a nested checkout.
- `projects/gaseous` is a symlink to the absolute path `/home/josh/mydock/projects/custom/gaseous`. It works on this machine and breaks on any other checkout path. `showProjects` lists `gaseous` twice: once through the symlink, once through `projects/custom/gaseous`.

## CLI entry point and dispatch

`bin/mydock` is the only entry point. It is a Bash script (`#!/bin/bash`). `MYDOCK_ROOT` is derived from `BASH_SOURCE`.

Startup always:

1. Creates `env/` and `projects/custom/` if missing.
2. Sources every `bin/inc/*.sh` into the current shell.
3. Exports `PROJECT` and `MYDOCK_ROOT` so Compose can interpolate them.

Dispatch rules:

| Invocation | Behavior |
| --- | --- |
| `mydock` | Prints command names and exits 1. |
| `mydock -h` | Prints command names and exits 0. Top-level `getopts` sees `$1`. |
| `mydock <command>` | Requires an executable `bin/commands/<command>.sh`. |
| `mydock update [options]` | Special-cased. No project argument. The remaining arguments are passed to `update.sh`. |
| `mydock <command> <project> [args]` | Project must be a directory under `projects/` or `projects/custom/`. `env/.<project>` is loaded or created. The command script is sourced with the project name and any further arguments. |
| Unknown command | Fatal message, command list, exit 1. |
| Unknown project | Fatal message, project list, exit 1. |

Command scripts are sourced, so `exit` inside a command or a project script exits the whole CLI. They are expected to be executable. `bin/inc/repos.sh` and `bin/inc/versions.sh` are mode `644`; that is fine, because includes are sourced. A non-executable file in `bin/commands/` is invisible to dispatch.

### Argument order

The supported shape is `mydock <command> <project> [flags]`.

`build.sh`, `start.sh`, and `stop.sh` each `shift` the project name away before sourcing the project script. Project `stop.sh` files parse `-c`, `-i`, and, on the app stacks, `-v`. So this works:

```bash
./bin/mydock stop laravel10-app-dev -civ
```

`getopts` in the command script itself runs before that shift, while `$1` is still the project name. `mydock build -h` never reaches `build.sh`: the dispatcher treats `-h` as a project name and rejects it. `mydock build debian -h` reaches `projects/debian/build.sh`, which ignores extra arguments. Help text inside `bin/commands/build.sh` is effectively unreachable. `mydock update -h` works, because `update` skips project validation and parses long options itself.

Flags must follow the project name. `mydock stop -c laravel10-app-dev` looks for a project named `-c`.

### Commands

**build.** Requires an executable `projects/<project>/build.sh`. It does not look in `projects/custom/`. A private project is buildable when a symlink under `projects/` points at it, which is how `gaseous` works. The command sets `PROJECT_COMPOSE_FILE` and then ignores it. The project script performs the real `docker build`.

**start.** Resolves `docker-compose.yml` and `start.sh` from `projects/<project>/`, then from `projects/custom/<project>/`. A missing executable `start.sh` is a fatal error. Compose alone is not enough to start a project. Every maintained `start.sh` ends in `docker compose up -d --force-recreate`. App projects also `docker compose build --pull` first.

**stop.** Resolves `stop.sh` the same way as start. If the file is missing or not executable, the command prints a warning and runs `docker stop <project>`. On failure it prints `docker ps` and leaves the operator to finish. It does not run `docker compose down`, and it does not stop the shared proxy or Adminer.

**push.** Requires a local image named `$DOCKER_REPO`. Missing repo names are filled from `bin/inc/repos.sh` or an interactive prompt. The command is `docker push "$DOCKER_REPO"` with no tag argument, so the tag implied by the name (usually `latest`) is what gets published.

**update.** See [Upstream version discovery](#upstream-version-discovery-and-the-update-workflow).

## Shared functions

All of `bin/inc/` is sourced for every command, including `update`. Project scripts call these functions as globals. There is no plugin interface beyond "be a sourced Bash file".

| File | Contract |
| --- | --- |
| `env.sh` | `getEnv` sources `env/.<project>` or creates an empty file. `setEnvItem` appends `KEY='value'` or rewrites the line with `sed -i`. |
| `repos.sh` | Default image names for the five base projects. `ensureDockerRepo` persists `DOCKER_REPO` into the env file. |
| `versions.sh` | Upstream lookups, the update plan, Dockerfile pin edits, and `var/update-state`. |
| `proxy.sh` | `buildRunProxy` defaults ports and cert dir, then recreates the proxy Compose stack. |
| `hosts.sh` | `addHost` appends `127.0.0.1` lines via `sudo` when `ping` of the name fails. |
| `working_copy.sh` | `createWorkingCopy` prompts for an application path and stores `WORKING_COPY`. Several project scripts reimplement this prompt and never call the function. |
| `adminer.sh` | `buildRunAdminer` adds `adminer.local` and recreates the Adminer stack. |

`setEnvItem` matches keys with `grep "${KEY}=*"`. In basic regular expressions `*` quantifies `=`, so the pattern matches the key text anywhere in the file. Replacement uses `sed` with `|` delimiters and no escaping of the value.

`addHost` accepts a comma-separated list (commit `bb68121`). It always `return`s 1, including after a successful edit. Callers ignore the status. Using `ping -c 3` as an existence check is slow, and a name that resolves through DNS is treated as already present even when `/etc/hosts` has no entry.

`getEnv` / `setEnvItem` trust `ENV` as a global. `update` reassigns it per project. A project script that changes `ENV` changes which file later helpers write.

## Project hierarchy and extensibility

A project is a directory the dispatcher can see. The extension mechanism is convention:

| File | Required? | What it is allowed to do |
| --- | --- | --- |
| `start.sh` | Required to start | Source-time access to every helper and to the env vars just loaded. Must start the stack. |
| `stop.sh` | Optional | Parse `-c` / `-i` / `-v` after the project name has been shifted off. |
| `build.sh` | Required to build | Run `docker build` or a project-specific preparation step. |
| `docker-compose.yml` | Expected for stacks that start | Interpolate `${PROJECT}`, `${MYDOCK_ROOT}`, `${WORKING_COPY}`, `${PROJECT_DOMAIN}`, `${HOST_PORT}`. |
| `Dockerfile` | Present for image-producing projects | Built by that project's `build.sh`, or by Compose at start time for app images. |

New CLI commands are new executable files in `bin/commands/`. They inherit the same globals. `update` is the only command with a hard-coded exception in the dispatcher.

This is the contract worth preserving: a project directory, an env file named `env/.<project>`, and lifecycle scripts the operator can read. The part that is an implementation detail is that those scripts must be valid Bash fragments sharing one global namespace with the CLI.

### Project classes

**Foundation images** (`debian`, `apache`, `php8-apache`, `php7-apache`, `redis`, `node`) have a `build.sh` that tags `$DOCKER_REPO`. Their `start.sh` runs a container from that image. Web foundation images also create the `mynet` network, prompt for a domain and host port, start the proxy, and edit `/etc/hosts`.

**Application stacks** (`laravel10-app-dev`, `local-php-app-example`, and the private `gaseous` tree) have no role in `mydock update`. They start a web container from `joshlrogers/php8-apache` plus a database. Laravel and the PHP example build a thin child image during `start`. `gaseous` uses the php8-apache image directly and still calls the `docker-compose` v1 binary. It has no `stop.sh`, so `mydock stop gaseous` falls through to `docker stop gaseous`, while the containers are named `gaseous-web` and `gaseous-db`.

`php7-apache` is a maintained tree with its own build and start scripts. It is absent from `repos.sh`, from the update cascade, and from the default image map. Building it prompts for `DOCKER_REPO` and queries the PHP 7 release API. PHP 7 is end of life. The tree is historical, kept so existing invocations still resolve.

### Env files

Observed keys, values omitted:

| File | Keys |
| --- | --- |
| `env/.debian`, `env/.apache`, `env/.php8-apache`, `env/.redis` | `DOCKER_REPO` |
| `env/.gaseous`, `env/.local-php-app-example` | `WORKING_COPY`, `PROJECT_DOMAIN`, `HOST_PORT` |

`env/.node` is not present until the first `build` or `start`. `update` sets `MYDOCK_NONINTERACTIVE=1`, which makes a missing default repo fatal instead of prompting. `start` does not set that variable. A cron run that reaches an interactive `read` will block.

Env files are shell scripts. `getEnv` sources them. Values are local operator state, which is why they are gitignored. They are also code, from the shell's point of view.

## Image dependencies and tagging

```
debian:bookworm                         public
└─ joshlrogers/debian                   PCRE, OpenSSL, and cURL built from source
   ├─ joshlrogers/apache                httpd, APR, APR-util, zlib from source
   │  ├─ joshlrogers/php8-apache        PHP 8 from source, mod_php
   │  │  └─ app child images            built at start from that base
   │  └─ joshlrogers/php7-apache        outside the update chain
   └─ joshlrogers/redis                 Redis from source

node:22-bookworm                        public
└─ joshlrogers/node                     WORKDIR, EXPOSE, npm start

mariadb:10.4, mysql:8.0.16, adminer, jwilder/nginx-proxy:1.5
                                        used as-is, never built by update
```

Default names live in `defaultDockerRepo`:

| Project | Default `DOCKER_REPO` |
| --- | --- |
| debian | `joshlrogers/debian` |
| apache | `joshlrogers/apache` |
| php8-apache | `joshlrogers/php8-apache` |
| redis | `joshlrogers/redis` |
| node | `joshlrogers/node` |
| anything else | empty, then an interactive prompt |

`docker build --tag` with that name and no `:version` publishes the image as `:latest`. Push sends that same ref. There is no git SHA tag, no upstream-version tag, and no record of the Dockerfile inputs beside the build log.

Compose files repeat the names as literals (`image: joshlrogers/apache`) rather than `${DOCKER_REPO}`. An env-file override changes what `build` and `push` tag, and leaves what `start` runs untouched.

Node is not a child of `joshlrogers/debian`. Its Dockerfile is `FROM node:22-bookworm`. Redis and Apache are children of the Debian image, so a Debian rebuild matters to them. A Node digest change does not.

`projects/redis/Dockerfile` declares `ARG ECR_REPOSITORY` and several Redis path ARGs before `FROM`. Arguments declared before `FROM` are not available to later instructions, and the later instructions never reference them. `build.sh` still passes them. `ECR_REPOSITORY` is an unused leftover. The image that matters is `ENV REDIS_VERSION`.

The Apache Dockerfile sets `PACKAGES_DEBIAN_RM` and then expands `${PACKAGE_DEBIAN_RM}` (missing the `S`). The purge step does not remove the package list it defined.

The PHP 8 Dockerfile takes `JPEG_VERSION` default `v9c` and then `cd`s into the hardcoded directory `jpeg-9c`. `libpng` is fetched over FTP.

## Upstream version discovery and the update workflow

`versions.sh` plus `update.sh` are the scheduler's brain. The dependency order is fixed in both the help text and the control flow:

```
debian → apache → php8-apache → redis → node
```

Node is checked independently. A Debian rebuild also marks Apache and Redis. An Apache rebuild also marks php8-apache. php7 and application projects are never marked.

| Component | Where the pin lives | How "latest" is found |
| --- | --- | --- |
| PCRE | `ENV PCRE_VERSION` in `projects/debian/Dockerfile` | HTML scrape of a SourceForge directory listing. On failure, keep the pin. |
| OpenSSL | `ENV OPENSSL_VERSION` | GitHub releases, same major, via `jq`. Fallback: scrape `openssl.org`. |
| cURL | `ENV CURL_VERSION` | GitHub `releases/latest`, tag rewritten from `curl-8_20_0` style to dotted form. Fallback: scrape `curl.se`. |
| Apache | Not in the Dockerfile. `ARG APACHE_VERSION` at build. Recorded in the state file. | `curl` of `https://downloads.apache.org/httpd/CHANGES_2.4`, line 2, field 4. `build.sh` repeats this scrape on every manual build. |
| PHP 8 | Same pattern, `ARG PHP_VERSION`. | `https://www.php.net/releases/index.php?json&version=8&max=1`, first key, requires `jq`. |
| PHP 7 | Only in `projects/php7-apache/build.sh` | Same API with `version=7`. |
| Redis | `ENV REDIS_VERSION` | GitHub releases, same major. Fallback: `redis_version` in the stable README. Empty result keeps the pin. |
| Node | `FROM` in `projects/node/web/Dockerfile` | Docker Hub digest of the current tag. The tag is never moved. `updateNodeDockerfileFrom` has no caller. |

`jq` is required for the PHP check. OpenSSL, cURL, and Redis have HTML fallbacks. Apache has none. A failed Apache fetch leaves `APACHE_LATEST` empty, and the planner treats Apache as up to date.

### State file

`var/update-state` is a sourced shell fragment:

```
LAST_RUN='...'
DEBIAN_PCRE='...'
DEBIAN_OPENSSL='...'
DEBIAN_CURL='...'
APACHE='...'
PHP8='...'
REDIS='...'
NODE_IMAGE='...'
NODE_DIGEST='...'
```

The copy on disk from the 2026-06-02 run records OpenSSL `3.2.0` and cURL `8.2.1`. The Dockerfile now pins OpenSSL `3.6.2` and cURL `8.20.0`. `checkAllUpdates` reads the Dockerfile and then sources the state file, which overwrites `DEBIAN_PCRE`, `DEBIAN_OPENSSL`, `DEBIAN_CURL`, and `NODE_IMAGE`. The planner therefore compares the state file to upstream for those Debian libraries. `REDIS` in the state file does not overwrite `REDIS_PINNED`, so Redis still follows the Dockerfile.

On a successful apply, `applyDebianPinUpdates` and `applyRedisPinUpdate` rewrite `ENV` lines in the tracked Dockerfiles. That is how scheduled updates change pins. They also dirty the git worktree. Apache and PHP versions are not written back into Dockerfiles. They exist only as build args and as `APACHE` / `PHP8` in the state file. `syncRecordedVersionsAfterBuild` copies the fetched version into the state file after a successful rebuild.

First run, when `var/update-state` is absent:

- Node is forced to "no rebuild".
- Apache and PHP version drift is ignored unless Debian itself needs a rebuild.
- The run still calls `persistUpdateState`, including in `--check` mode.

The second run has a baseline and will rebuild on version drift.

### Update command options

| Input | Effect |
| --- | --- |
| `--check` | Print the plan, persist state, do not build. |
| `--push` or `MYDOCK_UPDATE_PUSH=1` | `docker push` each image that was rebuilt. |
| `--quiet` or `MYDOCK_UPDATE_QUIET=1` | Build output goes to the log file only. |
| `MYDOCK_NONINTERACTIVE=1` | Set by `update` itself. Missing default repos abort. |

Logs:

- `var/logs/update-YYYYMMDD.log` — summary lines, and push output.
- `var/logs/build-<project>-YYYYMMDD-HHMMSS.log` — that project's build output.

Manual `mydock build` writes neither file. There is no retention policy, no lock file, and no status other than the log text and the process exit code.

Failure handling inside `update` is the strictest in the repo. The build is sourced under `tee` or a redirect, `PIPESTATUS` is checked, and a failed project aborts the rest of the chain. Images rebuilt earlier in that run stay rebuilt. Push failure aborts the remaining pushes. `checkAllUpdates` itself returns 0 even when an individual fetch fails.

Direct `build.sh` scripts for Apache and PHP use a bare `exit` when the version scrape returns nothing. In Bash that is exit status 0.

### Cron

`scripts/cron-update.sh` exports `MYDOCK_NONINTERACTIVE=1` and `MYDOCK_UPDATE_QUIET=1`, then `exec`s `bin/mydock update` with any extra arguments. It does not set `MYDOCK_UPDATE_PUSH`. The README's weekly crontab example sets that variable in the crontab environment and appends stdout to `var/logs/cron.log`. The script does not create `cron.log` on its own.

The schedule is host cron. Nothing in the repo installs the crontab.

## Docker networking, proxy, and runtime configuration

Web and Redis `start.sh` scripts run `docker network create mynet`, ignoring the error if it already exists. Compose files attach to `mynet` as `external: true`.

The proxy is one shared container named `mynet`, built from `jwilder/nginx-proxy:1.5`, with `utilities/proxy/mynet.conf` copied in to raise proxy buffer sizes and timeouts. Host ports default to 80 and 443. The cert directory defaults to `/usr/local/apache2/ssl`, which is a path from inside the Apache image, used here as the host side of a bind mount. The `ssl/` directory in the repo is empty and is not that default.

The proxy container bind-mounts `/var/run/docker.sock` read-only at `/tmp/docker.sock`. nginx-proxy watches the Docker API and routes by the `VIRTUAL_HOST` environment variable on other containers. That socket mount is what makes the current local proxy work. It is also full control of the host Docker daemon for anyone who can use it. Kubernetes build jobs in later phases must not copy this pattern.

Every `buildRunProxy` uses `up -d --force-recreate`. `HOST_PORT` is per-project env state, while the proxy is global. Starting a second project with a different port recreates the proxy and moves the published port. One edge listener serves every project.

Adminer joins `mynet`, publishes `8080:8080`, and sets labels `nginx-proxy.host`, `nginx-proxy.port`, and `nginx-proxy.ssl`. nginx-proxy selects upstreams with `VIRTUAL_HOST`, not those labels. Adminer is reached on port 8080. `addHost adminer.local` still runs. The comment in several `stop.sh` files says Adminer is removed when the project stops. No `stop.sh` stops or removes Adminer.

Application Compose files mount the operator's working tree into the web container, mount a named volume `data` for MySQL or MariaDB, and set `MYSQL_ROOT_PASSWORD=password`. The Laravel database service sets `privileged: true`. The Laravel vhost still writes logs under `/var/log/gaseous/`, copied from an older project.

Container names are explicit: `<project>` for single-container stacks, `<project>-web` and `<project>-db` for app stacks, `mynet` for the proxy, `adminer` for Adminer. Stop scripts for single-container projects call `docker stop <project>` and, with `-c` / `-i`, `docker rm` and `docker rmi`. App stop scripts name the web and db containers. With `-i` they remove `<project>_db`. With `-v` they remove `<project>_data`. Those image and volume names follow Compose v1 naming. Compose v2 on this machine is 2.40.3. Whether those names still match is unverified, because the daemon was not available during the audit. Milestone 1 should record the real names.

`restart: always` is set on the stacks. There are no healthchecks. Start does not wait for MySQL to accept connections.

Debian's Compose file is a long-running `tty: true` container with an unused `data` volume and no command override. The image's default command is the Debian image default, not a service.

## Error handling and platform assumptions

The orchestration scripts do not use `set -e`, `set -u`, or `set -o pipefail`. `update.sh` is the exception that inspects `PIPESTATUS`. Elsewhere a failed `docker` command is reported only when the author wrote an explicit check. The exit status of a sourced script is the status of its last command, so a failing `docker build` at the end of `projects/debian/build.sh` does propagate. A bare `exit` earlier in the Apache and PHP build scripts does not signal failure.

Assumptions baked into the scripts:

- Bash, GNU `sed -i`, GNU `date -Iseconds`, and `sudo` for `/etc/hosts`.
- A Docker daemon on the default socket, and a user who can talk to it. The README suggests the `docker` group, optionally a dedicated `mydock` user.
- Docker Compose v2's `docker compose` subcommand. `gaseous` still calls `docker-compose`.
- `curl` on the host. `jq` for PHP updates. `wget` inside image builds.
- An interactive terminal for first-time env prompts.
- Linux paths and `/etc/hosts`. WSL2 can regenerate `/etc/hosts`.
- Docker Hub, and the `joshlrogers/` namespace as the default.
- Ability to compile OpenSSL, cURL, PCRE, httpd, PHP, and Redis during `docker build`. Those builds are long and network-heavy. The orchestration around them is not the slow part.
- A single host. There is no remote Docker context, no cluster, and no build lock.

PCRE 8.45 is the PCRE 1 line, installed under `/usr/local`, and Apache is configured with `--with-pcre=/usr/local/bin/pcre-config`. Commit `f9dc10b` calls this out as an Apache/PCRE workaround. Replacing it with the distribution PCRE2 is a behavior change and needs a real image build before anyone treats it as cleanup.

## Tests

There are no automated tests. The practical regression suite is "run the command on this workstation". `var/logs/build-*-20260602-*.log` shows that debian, apache, and php8-apache have been built here. That history is gitignored and is not a test.

## What must be preserved

These are product decisions visible in the layout, the README, and the command surface:

1. One CLI, with `build`, `start`, `stop`, `push`, and `update`, and project discovery from `projects/` plus `projects/custom/`.
2. A project is a directory of Dockerfiles, Compose files, and lifecycle scripts. Private projects stay out of git.
3. Per-project configuration stays in `env/.<project>`, separate from the project definition.
4. The base image chain and its order: Debian, then Apache, then PHP 8, with Redis rebuilt when Debian changes.
5. Manual build of a project, and a non-interactive update suitable for cron.
6. Local image names and the ability to push them to a registry the operator configures.
7. A shared local network and a single reverse proxy that routes by host name, plus optional Adminer and `/etc/hosts` entries for local domains.
8. Stop flags `-c`, `-i`, and `-v` where the project script implements them, in the position after the project name.
9. Logs of automated builds on the local disk.

## Implementation limits

These are accidents of the current scripts. Compatibility tests should record them so a port does not freeze them in by mistake, and so a cleanup does not land silently inside a port.

| Limit | Why it matters |
| --- | --- |
| One floating tag per image | The stated goal of versioned releases has no data model yet. |
| Update chain is a Bash `if` ladder | A new base image requires editing `update.sh` and `versions.sh`. |
| Dockerfile `ENV` lines are rewritten in place | Scheduled updates change tracked files. State-file values override the Dockerfile for Debian library pins. |
| Scraped HTML for Apache and PCRE | Upstream page edits look like "no update" or a bad version. |
| `build` ignores `projects/custom` unless a `projects/` path exists | Private projects depend on a symlink the dispatcher does not know about. |
| `projects/gaseous` is an absolute symlink; `projects/custom` is a gitlink without `.gitmodules` | Fresh clones do not reproduce this workstation. |
| Command-level `-h` is unreachable for build/start/stop | Help exists in the scripts and does not run for the documented invocation. |
| `php8-apache` and `php7-apache` call `addHost` with `PROJECT_LOCAL_DOMAIN` | The prompt stores `PROJECT_DOMAIN`. The hosts entry gets an empty name. Apache, Node, Laravel, and the example app pass `PROJECT_DOMAIN`. |
| `gaseous` uses `docker-compose` and has no `stop.sh` | v1 binary and the generic `docker stop` fallback. |
| Shared proxy port and `docker.sock` | Correct for this single-host proxy. Unsafe and meaningless as a Kubernetes build mechanism. |
| No job identity, metrics, or queryable history | Logs are unstructured files. Two cron runs can overlap. |
| Example database password `password`, Laravel `privileged: true` | Local convenience copied into project Compose files. |
| Apache purge typo, Redis ARGs before `FROM`, unused `updateNodeDockerfileFrom`, empty `projects/node/web/docker-entrypoint.sh` | Dead or no-op code. Safe to leave until a change touches those files with a build to prove it. |

## Modernization opportunities

The hierarchy already separates control, shared behavior, project definitions, and env state. A Python core can sit in the control layer and keep calling project scripts while each command is replaced.

The highest-leverage gaps, in the order they unblock later work:

1. A characterization suite that locks dispatch, discovery, the update plan, cascade rules, and env-file behavior, using recorded upstream responses instead of the network.
2. A real build record: project, requested versions, image id, digest, log path, start, finish, trigger, exit code. The floating tag can stay as a compatibility alias.
3. Version discovery behind a small interface that returns structured releases, so a human or a schedule can choose a version other than "latest".
4. An execution backend boundary so `start`/`stop` can target Docker now and Kubernetes later without a second CLI.
5. Retiring the host-wide `docker.sock` proxy only when a local Ingress replaces it. Building images on the host BuildKit, and loading them into a local cluster, does not require that socket inside the cluster.
