import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[3]
LAUNCHER = ROOT / "docker/single-container/load-and-run.sh"


class SingleContainerLauncherTest(unittest.TestCase):
    def setUp(self):
        if not shutil.which("bash") or not shutil.which("sha256sum"):
            self.skipTest("bash and sha256sum are required")
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.bundle = root / "bundle"
        self.bundle.mkdir()
        shutil.copy(LAUNCHER, self.bundle / "load-and-run.sh")
        (self.bundle / "image.tar").write_bytes(b"test image")
        (self.bundle / "image.txt").write_text("ragflow-single:test\n", encoding="utf-8")
        checksums = []
        for name in ("image.tar", "image.txt"):
            digest = hashlib.sha256((self.bundle / name).read_bytes()).hexdigest()
            checksums.append(f"{digest}  {name}")
        (self.bundle / "SHA256SUMS").write_text("\n".join(checksums) + "\n", encoding="utf-8")

        bin_dir = root / "bin"
        bin_dir.mkdir()
        docker = bin_dir / "docker"
        docker.write_text(
            "#!/usr/bin/env bash\n"
            'printf "%s\\n" "$*" >> "$FAKE_DOCKER_LOG"\n'
            'case "$1 $2" in\n'
            '  "container inspect") exit "${FAKE_CONTAINER_EXISTS:-1}" ;;\n'
            '  "volume inspect") exit "${FAKE_VOLUME_EXISTS:-1}" ;;\n'
            '  "volume create") echo "$3" ;;\n'
            '  "image load") exit 0 ;;\n'
            '  "run -d") echo test-container ;;\n'
            "esac\n",
            encoding="utf-8",
        )
        docker.chmod(0o755)
        self.log = root / "docker.log"
        self.env = os.environ.copy()
        self.env.update(PATH=f"{bin_dir}{os.pathsep}{self.env['PATH']}", FAKE_DOCKER_LOG=str(self.log))
        self.env.pop("FAKE_CONTAINER_EXISTS", None)
        self.env.pop("FAKE_VOLUME_EXISTS", None)
        self.env.pop("RAGFLOW_CONTAINER_NAME", None)

    def run_launcher(self, *args, **settings):
        env = self.env.copy()
        env.update(settings)
        result = subprocess.run(
            ["bash", str(self.bundle / "load-and-run.sh"), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        return result, self.log.read_text(encoding="utf-8") if self.log.exists() else ""

    def test_fresh_install_creates_its_own_volume(self):
        result, log = self.run_launcher()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("container inspect zsre", log)
        self.assertIn("run -d --name zsre ", log)
        self.assertIn("volume create ragflow_single_data", log)
        self.assertIn("type=volume,source=ragflow_single_data,target=/data", log)
        self.assertIn("127.0.0.1:3307:3306", log)
        self.assertIn("127.0.0.1:11435:11434", log)
        self.assertIn("9381:9381", log)
        self.assertIn("ragflow-single:test", log)

    def test_container_name_can_be_overridden(self):
        result, log = self.run_launcher(RAGFLOW_CONTAINER_NAME="custom-name")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("container inspect custom-name", log)
        self.assertIn("run -d --name custom-name ", log)

    def test_existing_volume_requires_explicit_reuse(self):
        result, log = self.run_launcher(FAKE_VOLUME_EXISTS="0")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("image load", log)
        self.assertNotIn("run -d", log)

    def test_reuse_requires_an_existing_volume(self):
        result, log = self.run_launcher("--reuse-data")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("volume create", log)
        self.assertNotIn("run -d", log)

    def test_reuse_keeps_the_existing_volume(self):
        result, log = self.run_launcher("--reuse-data", FAKE_VOLUME_EXISTS="0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("volume create", log)
        self.assertIn("type=volume,source=ragflow_single_data,target=/data", log)

    def test_existing_container_is_not_replaced(self):
        result, log = self.run_launcher(FAKE_CONTAINER_EXISTS="0")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("image load", log)
        self.assertNotIn("run -d", log)


if __name__ == "__main__":
    unittest.main()
