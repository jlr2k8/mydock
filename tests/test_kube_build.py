import argparse
import base64
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tarfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("kube_build", ROOT / "scripts/kube-build.py")
kb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kb)


def args(project="apache", **kwargs):
    defaults = dict(project=project, namespace="mydock-builds",
                    output_image="registry.example.com/dev/apache:run-1",
                    builder_image="docker.io/moby/buildkit:verified",
                    buildkit_address="tcp://buildkit.builds.svc:1234",
                    tls_secret="client-tls", registry_secret="registry-creds",
                    base_image="registry.example.com/dev/debian:run-1",
                    version="2.4.62")
    defaults.update(kwargs)
    return argparse.Namespace(**defaults)


class BuildJobTests(unittest.TestCase):
    def test_all_projects(self):
        for project in kb.PROJECTS:
            with self.subTest(project=project):
                version = {"apache": "2.4.62", "php8-apache": "8.4.1"}.get(project)
                base = args().base_image if project in kb.DEPENDENTS else None
                manifest = kb.render(args(project, version=version, base_image=base))
                config, job = manifest["items"]
                self.assertEqual(config["metadata"]["name"], job["metadata"]["name"])
                self.assertTrue(config["immutable"])
                with tarfile.open(fileobj=io.BytesIO(base64.b64decode(
                        config["binaryData"]["context.tar"]))) as tar:
                    self.assertIn("Dockerfile", tar.getnames())
                    self.assertFalse(any(name.endswith(".swp") for name in tar.getnames()))
                pod = job["spec"]["template"]["spec"]
                self.assertFalse(pod["automountServiceAccountToken"])
                self.assertFalse(any("hostPath" in v for v in pod["volumes"]))
                self.assertEqual(pod["restartPolicy"], "Never")
                self.assertEqual(job["spec"]["backoffLimit"], 0)
                client = pod["containers"][0]
                self.assertFalse(client["securityContext"]["allowPrivilegeEscalation"])
                self.assertIn("type=image,name=registry.example.com/dev/apache:run-1,push=true",
                              client["args"])
                if version:
                    self.assertIn(f"build-arg:{kb.PROJECTS[project][1]}={version}", client["args"])
                if base:
                    self.assertIn(f"build-arg:MYDOCK_BASE_IMAGE={base}", client["args"])

    def test_invalid_arguments(self):
        for override in [
            {"base_image": args().output_image}, {"version": "2.4.62; echo bad"}, {"version": None}, {"base_image": None},
            {"output_image": "joshlrogers/apache:latest"},
            {"output_image": "registry.example.com/dev/apache:latest"},
            {"output_image": "registry.example.com/dev/apache:tag,push=false"},
            {"builder_image": "moby/buildkit:master"},
            {"namespace": "bad/name"}, {"buildkit_address": "http://server:1234"},
            {"buildkit_address": "tcp://server:99999"},
        ]:
            with self.subTest(override=override), self.assertRaises(ValueError):
                kb.render(args(**override))

    def test_unique_run_names(self):
        a = kb.render(args())["items"][1]["metadata"]["name"]
        b = kb.render(args())["items"][1]["metadata"]["name"]
        self.assertNotEqual(a, b)

    def test_render_uses_committed_tree(self):
        config = kb.render(args())["items"][0]
        with tarfile.open(fileobj=io.BytesIO(base64.b64decode(
                config["binaryData"]["context.tar"]))) as tar:
            expected = kb.git("show", "HEAD:projects/apache/Dockerfile")
            self.assertEqual(tar.extractfile("Dockerfile").read(), expected)

    def test_submit_requires_context(self):
        with self.assertRaises(SystemExit) as result:
            kb.main(["apache", "--namespace", "dev", "--output-image", args().output_image,
                     "--builder-image", args().builder_image, "--buildkit-address",
                     args().buildkit_address, "--tls-secret", "client-tls", "--registry-secret",
                     "registry-creds", "--submit"])
        self.assertEqual(result.exception.code, 2)

    def test_submit_calls_create(self):
        manifest = kb.render(args())
        with patch.object(kb, "render", return_value=manifest), \
                patch.object(kb.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
            result = kb.main(["apache", "--namespace", "dev", "--output-image", args().output_image,
                              "--builder-image", args().builder_image, "--buildkit-address",
                              args().buildkit_address, "--tls-secret", "client-tls",
                              "--registry-secret", "registry-creds", "--base-image", args().base_image,
                              "--version", "2.4.62", "--submit", "--kube-context", "test"])
            self.assertEqual(result, 0)
            self.assertEqual(run.call_args.args[0],
                ["kubectl", "--context", "test", "-n", "dev", "create", "-f", "-"])
            self.assertEqual(json.loads(run.call_args.kwargs["input"])["kind"], "List")


if __name__ == "__main__":
    unittest.main()
