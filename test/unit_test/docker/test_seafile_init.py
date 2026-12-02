import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "docker/seafile/init-libraries.sh"


class SeafileInitializationTest(unittest.TestCase):
    def setUp(self):
        if not shutil.which("bash") or not shutil.which("python3"):
            self.skipTest("bash and python3 are required")
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        curl = root / "curl"
        curl.write_text(
            "#!/usr/bin/env bash\n"
            'case "$*" in\n'
            '  *"/api2/ping/"*) echo pong ;;\n'
            '  *"/api2/auth-token/"*) echo \'{"token":"fake"}\' ;;\n'
            '  *"/api2/repos/"*)\n'
            '    if [[ " $* " == *" -X POST "* ]]; then echo "$*" >> "$FAKE_CREATE_LOG"; echo "{}";\n'
            '    else printf "%s" "$FAKE_REPOS"; fi ;;\n'
            "  *) exit 1 ;;\n"
            "esac\n",
            encoding="utf-8",
        )
        curl.chmod(0o755)
        self.log = root / "created.log"
        self.env = os.environ.copy()
        self.env.update(PATH=f"{root}{os.pathsep}{self.env['PATH']}", FAKE_CREATE_LOG=str(self.log))

    def run_init(self, repos):
        env = self.env.copy()
        env["FAKE_REPOS"] = repos
        result = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, check=False)
        created = self.log.read_text(encoding="utf-8") if self.log.exists() else ""
        return result, created

    def test_escaped_chinese_names_are_not_recreated(self):
        repos = json.dumps([{"name": name} for name in ("日报", "周报", "数据库镜像")], ensure_ascii=True)
        result, created = self.run_init(repos)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(created, "")
        self.assertEqual(result.stdout.count("already exists"), 3)

    def test_missing_library_is_created(self):
        repos = json.dumps([{"name": name} for name in ("日报", "周报")], ensure_ascii=True)
        result, created = self.run_init(repos)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("name=数据库镜像", created)
        self.assertEqual(len(created.splitlines()), 1)

    def test_invalid_list_does_not_create_libraries(self):
        result, created = self.run_init("not-json")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(created, "")


if __name__ == "__main__":
    unittest.main()
