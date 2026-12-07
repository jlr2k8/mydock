#!/usr/bin/env python3
"""Render a single MyDock build Job and its immutable Git context."""
import argparse
import base64
import io
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
PROJECTS = {
    "debian": ("projects/debian", None, None),
    "apache": ("projects/apache", "APACHE_VERSION", "2.4"),
    "php8-apache": ("projects/php8-apache", "PHP_VERSION", "8"),
    "redis": ("projects/redis", None, None),
    "node": ("projects/node/web", None, None),
}
DEPENDENTS = {"apache", "php8-apache", "redis"}
DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
# Require explicit registry host and immutable digest or a non-latest tag.
IMAGE = re.compile(
    r"(?:[a-z0-9.-]+(?::[0-9]+)?)/"
    r"(?:[a-z0-9]+(?:[._-][a-z0-9]+)*/)*"
    r"[a-z0-9]+(?:[._-][a-z0-9]+)*"
    r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}|@sha256:[a-f0-9]{64})"
)


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args])


def image_ref(value, *, output=False):
    if not IMAGE.fullmatch(value) or value.endswith(":latest"):
        raise ValueError("Use an explicit registry/image:tag (not latest) or image@sha256:digest")
    host = value.split("/", 1)[0]
    if "." not in host and ":" not in host and host != "localhost":
        raise ValueError("Image reference must include a fully qualified registry")
    if output and "@" in value:
        raise ValueError("Output image requires an explicit tag, not a digest")
    return value


def validate_label(value, field):
    if not DNS_LABEL.fullmatch(value):
        raise ValueError(f"{field} must be a DNS label (lowercase, up to 63 characters)")


def snapshot(context, commit):
    # Archive the exact committed tree, NOT local env/, custom projects, or untracked files.
    archive = git("archive", "--format=tar", commit, context)
    bundle = io.BytesIO()
    total, paths = 0, set()
    with tarfile.open(fileobj=io.BytesIO(archive)) as source, \
            tarfile.open(fileobj=bundle, mode="w") as target:
        for entry in source:
            if entry.isdir():
                continue
            relative = PurePosixPath(entry.name).relative_to(context)
            if any(part.startswith(".") for part in relative.parts) and relative.name != ".dockerignore":
                continue
            if not entry.isfile() or ".." in relative.parts:
                raise ValueError(f"Unsupported build context entry: {entry.name}")
            total += entry.size
            if total > 700 * 1024:
                raise ValueError("Build context exceeds the 700 KiB prototype limit")
            paths.add(str(relative))
            clean = tarfile.TarInfo(str(relative))
            clean.size, clean.mode = entry.size, entry.mode & 0o777
            clean.mtime = entry.mtime
            target.addfile(clean, source.extractfile(entry))
    if "Dockerfile" not in paths:
        raise ValueError("Committed build context does not contain a Dockerfile")
    return {"context.tar": base64.b64encode(bundle.getvalue()).decode("ascii")}


def render(args):
    context, version_arg, major = PROJECTS[args.project]
    for field in ("namespace", "tls_secret", "registry_secret"):
        validate_label(getattr(args, field), field)
    if not re.fullmatch(r"tcp://[a-zA-Z0-9.-]+:[0-9]{1,5}", args.buildkit_address):
        raise ValueError("BuildKit address must be tcp://hostname:port")
    port = int(args.buildkit_address.rsplit(":", 1)[1])
    if not 1 <= port <= 65535:
        raise ValueError("Invalid BuildKit port")
    image_ref(args.output_image, output=True)
    image_ref(args.builder_image)
    opts = []
    if version_arg:
        pattern = r"2\.4\.[0-9]+" if major == "2.4" else r"8\.[0-9]+\.[0-9]+"
        if not args.version or not re.fullmatch(pattern, args.version):
            raise ValueError(f"{args.project} requires --version matching {major}.x release")
        opts += ["--opt", f"build-arg:{version_arg}={args.version}"]
    elif args.version is not None:
        raise ValueError(f"{args.project} uses the committed Dockerfile pins; --version is not supported")
    if args.project in DEPENDENTS:
        if args.base_image == args.output_image:
            raise ValueError("Base and output image references must differ")
        if not args.base_image:
            raise ValueError(f"{args.project} requires an explicit --base-image")
        opts += ["--opt", f"build-arg:MYDOCK_BASE_IMAGE={image_ref(args.base_image)}"]
    elif args.base_image is not None:
        raise ValueError(f"{args.project} does not support --base-image")

    commit = git("rev-parse", "HEAD").decode().strip()
    data = snapshot(context, commit)
    name = f"mydock-{args.project}-{uuid.uuid4().hex[:10]}"
    labels = {
        "app.kubernetes.io/name": "mydock-build",
        "mydock.io/project": args.project,
        "mydock.io/run": name,
    }
    meta = {"name": name, "namespace": args.namespace, "labels": labels}
    annotations = {
        "mydock.io/source-commit": commit,
        "mydock.io/output-image": args.output_image,
    }
    if args.version:
        annotations["mydock.io/version"] = args.version
    if args.base_image:
        annotations["mydock.io/base-image"] = args.base_image
    config = {
        "apiVersion": "v1", "kind": "ConfigMap", "metadata": meta,
        "immutable": True, "binaryData": data,
    }
    if len(json.dumps(config).encode()) > 950 * 1024:
        raise ValueError("Encoded context exceeds the ConfigMap prototype limit")
    command = [
        "--addr", args.buildkit_address,
        "--tlscacert", "/tls/ca.crt",
        "--tlscert", "/tls/tls.crt",
        "--tlskey", "/tls/tls.key",
        "build", "--frontend", "dockerfile.v0",
        "--local", "context=/context", "--local", "dockerfile=/context",
        "--progress", "plain",
    ] + opts + ["--output", f"type=image,name={args.output_image},push=true"]
    mounts = [
        {"name": "context", "mountPath": "/context", "readOnly": True},
        {"name": "tls", "mountPath": "/tls", "readOnly": True},
        {"name": "registry", "mountPath": "/registry", "readOnly": True},
        {"name": "tmp", "mountPath": "/tmp"},
    ]
    job = {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": dict(meta, annotations=annotations),
        "spec": {
            "backoffLimit": 0, "activeDeadlineSeconds": 14400,
            "template": {
                "metadata": {"labels": labels, "annotations": annotations},
                "spec": {
                    "restartPolicy": "Never", "automountServiceAccountToken": False,
                    "securityContext": {"runAsNonRoot": True, "runAsUser": 1000,
                                        "runAsGroup": 1000, "fsGroup": 1000,
                                        "seccompProfile": {"type": "RuntimeDefault"}},
                    "initContainers": [{
                        "name": "prepare-context", "image": args.builder_image,
                        "command": ["tar", "-xf", "/snapshot/context.tar", "-C", "/context"],
                        "securityContext": {"allowPrivilegeEscalation": False,
                                            "readOnlyRootFilesystem": True,
                                            "capabilities": {"drop": ["ALL"]}},
                        "volumeMounts": [
                            {"name": "snapshot", "mountPath": "/snapshot", "readOnly": True},
                            {"name": "context", "mountPath": "/context"},
                        ],
                    }],
                    "containers": [{
                        "name": "build", "image": args.builder_image,
                        "command": ["buildctl"], "args": command,
                        "env": [{"name": "DOCKER_CONFIG", "value": "/registry"},
                                {"name": "HOME", "value": "/tmp"}],
                        "securityContext": {"allowPrivilegeEscalation": False,
                                            "readOnlyRootFilesystem": True,
                                            "capabilities": {"drop": ["ALL"]}},
                        "resources": {"requests": {"cpu": "100m", "memory": "64Mi"},
                                      "limits": {"cpu": "1", "memory": "512Mi"}},
                        "volumeMounts": mounts,
                    }],
                    "volumes": [
                        {"name": "snapshot", "configMap": {"name": name}},
                        {"name": "context", "emptyDir": {}},
                        {"name": "tls", "secret": {"secretName": args.tls_secret}},
                        {"name": "registry", "secret": {"secretName": args.registry_secret,
                            "items": [{"key": ".dockerconfigjson", "path": "config.json"}]}},
                        {"name": "tmp", "emptyDir": {}},
                    ],
                },
            },
        },
    }
    return {"apiVersion": "v1", "kind": "List", "items": [config, job]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", choices=PROJECTS)
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--output-image", required=True)
    parser.add_argument("--builder-image", required=True, help="Pinned image containing buildctl and tar")
    parser.add_argument("--buildkit-address", required=True, help="Remote mTLS-enabled buildkitd")
    parser.add_argument("--tls-secret", required=True, help="Secret with ca.crt, tls.crt and tls.key")
    parser.add_argument("--registry-secret", required=True, help="docker-registry Secret")
    parser.add_argument("--version", help="Exact Apache or PHP release")
    parser.add_argument("--base-image", help="Explicit parent image for dependent projects")
    parser.add_argument("--submit", action="store_true", help="Create resources instead of printing JSON")
    parser.add_argument("--kube-context", help="Required with --submit")
    args = parser.parse_args(argv)
    if args.submit != bool(args.kube_context):
        parser.error("--submit and --kube-context must be supplied together")
    try:
        manifest = render(args)
        payload = json.dumps(manifest, indent=2) + "\n"
        if not args.submit:
            print(payload, end="")
            return 0
        name = manifest["items"][1]["metadata"]["name"]
        print(f"Submitting {name} in {args.kube_context}/{args.namespace}", file=sys.stderr)
        # create (not apply) prevents accidentally modifying existing runs.
        result = subprocess.run(
            ["kubectl", "--context", args.kube_context, "-n", args.namespace, "create", "-f", "-"],
            input=payload, text=True, check=False,
        )
        if result.returncode:
            print(f"Submission failed; inspect job/configmap {name} for partial creation.", file=sys.stderr)
        return result.returncode
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"mydock kube-build: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
