# Experimental Kubernetes build jobs

The first phase adds a remote-build execution path alongside the existing
Bash/Docker Compose lifecycle. Nothing in `build`, `start`, `stop`, `push`, or
`update` automatically uses Kubernetes.

## Architecture

- MyDock CLI: select one public base-image project, output image and versions.
- Immutable ConfigMap: contains a tar of that project's context from Git HEAD.
- Kubernetes Job: extracts the snapshot, then runs an unprivileged BuildKit
  client. It does not mount a host socket or start a container daemon.
- Dedicated remote BuildKit daemon: compiles the image using its configured
  workers and pushes the resulting image to the explicitly selected registry.

BuildKit is a **prerequisite**, not provisioned by this prototype. Use a trusted,
dedicated BuildKit service with mutual TLS, suitable resources for source
compilation, a network policy limiting access, and a registry that the daemon
can reach. Do not expose the daemon as an unauthenticated public service.
Use an approved, explicitly versioned or digest-pinned client image containing
`buildctl` and `tar` (for example a compatible moby/buildkit image).
The namespace must already exist and contain:

- A TLS Secret with `ca.crt`, `tls.crt`, and `tls.key` for BuildKit client
  authentication. The daemon certificate must match its hostname.
- A docker-registry Secret containing `.dockerconfigjson` with appropriately
  scoped registry credentials. Use a separate experimental image repository
  rather than overwriting existing MyDock images.

The client needs Python 3 and Git; submission also needs kubectl and permission
to create Jobs and ConfigMaps in the selected namespace. The Job itself does
not receive Kubernetes API credentials. Client-side resources are not the
resources used for compilation on the remote daemon.

## Render a Job without touching the cluster

Example values below are placeholders; replace registry, client image,
secrets and address with your actual test infrastructure. The version below
is an example of an explicit release, not a current-release recommendation.

```bash
./bin/mydock kube-build apache \
  --version 2.4.62 \
  --base-image registry.example.com/mydock-dev/debian:build-001 \
  --output-image registry.example.com/mydock-dev/apache:2.4.62-build-001 \
  --builder-image registry.example.com/tools/buildkit:approved-version \
  --namespace mydock-builds \
  --buildkit-address tcp://buildkit.builds.svc.cluster.local:1234 \
  --tls-secret buildkit-client-tls \
  --registry-secret registry-credentials > job.json
```

The rendered JSON is a Kubernetes List. Inspect it first; it includes both the
Job and its immutable source ConfigMap. It is generated from committed HEAD,
not the working tree; local changes, custom projects, env files and ignored
scratch files aren't sent to the cluster. Commit changes before rendering.
This prototype limits context size to 700 KiB before archive overhead.

To submit an inspected file:

```bash
kubectl --context YOUR_TEST_CONTEXT create -f job.json
```

Alternatively repeat the render command with
`--submit --kube-context YOUR_TEST_CONTEXT` (omit output redirection).
Submission is opt-in and creates resources; the command doesn't wait for
compilation. Both submission paths can push an image when the build succeeds.
Use a new, unique output tag for each run; this does not enforce registry tag
immutability. Submission of a multi-resource List is not atomic.

## Supported projects

| Project | Version behavior | Parent |
| --- | --- | --- |
| debian | Committed Dockerfile pins | Dockerfile default |
| apache | Required exact 2.4.x | Explicit `--base-image` (built Debian image) |
| php8-apache | Required exact 8.x.y | Explicit `--base-image` (built Apache image) |
| redis | Committed Dockerfile pin | Explicit `--base-image` (built Debian image) |
| node | Committed Dockerfile image tag | Dockerfile default |

The Dockerfile parent defaults are unchanged for legacy builds. PHP 7 and
application/Compose templates are out of scope. This first phase submits
one build at a time: build Debian before Apache and Redis, and Apache before
PHP; Node is independent. Wait for successful parent builds and pass their
image references (prefer digests). Existing Dockerfiles still resolve their
own upstream dependencies and aren't guaranteed bit-reproducible.

## Inspect and clean up

```bash
kubectl --context YOUR_TEST_CONTEXT -n mydock-builds get jobs \
  -l app.kubernetes.io/name=mydock-build
kubectl --context YOUR_TEST_CONTEXT -n mydock-builds logs job/JOB_NAME -f
kubectl --context YOUR_TEST_CONTEXT -n mydock-builds describe job JOB_NAME
# Once logs/status are no longer needed, remove only the selected run:
kubectl --context YOUR_TEST_CONTEXT -n mydock-builds delete job,configmap \
  -l mydock.io/run=JOB_NAME
```

Job success means BuildKit returned success exporting/pushing the image.
Jobs have no automatic retries, a four-hour deadline, and unique run labels.
Job and ConfigMap are both retained for inspection; remove them together.
If submission partially fails, inspect the named resources before cleanup.

## Next phases

- Make the upstream version discovery and dependency plan non-interactive and
  deterministic; schedule through a CronJob only after success/failure and
  publication semantics are verified.
- Record successful image digests, release versions, build duration, errors
  and historical logs in durable storage; expose them to Prometheus/Grafana.
- Build a small authenticated selection/trigger UI or API; Grafana remains
  the observability surface, not an unrestricted remote command executor.
- Validate with a real BuildKit/Kubernetes sandbox before enabling automation.

Local tests: `python3 -m unittest discover -s tests -v`.
