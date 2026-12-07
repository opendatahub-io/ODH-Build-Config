"""Local Git integration tests. Run: uv run --no-project python -m unittest discover -s tests -v"""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/push-bundle-sync.sh"
GIT = shutil.which("git")


class PushBundleSyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                        GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.com",
                        GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.com")
        self.remote = self.root / "remote.git"
        self.local = self.root / "local"
        self.rival = self.root / "rival"
        self.git(self.root, "init", "--bare", "--initial-branch=main", str(self.remote))
        self.git(self.root, "clone", str(self.remote), str(self.local))
        self.commit(self.local, "bundle", "original\n")
        self.git(self.local, "push", "origin", "main")
        self.git(self.root, "clone", str(self.remote), str(self.rival))
        (self.local / "bundle").write_text("generated\n")
        self.git(self.local, "add", "bundle")

    def git(self, cwd, *args):
        return subprocess.run([GIT, "-C", str(cwd), *args], env=self.env,
                              check=True, text=True, capture_output=True).stdout.strip()

    def commit(self, repo, name, content):
        (repo / name).write_text(content)
        self.git(repo, "add", name)
        self.git(repo, "commit", "-m", f"Update {name}")

    def advance_remote(self, name="catalog", content="concurrent\n"):
        self.commit(self.rival, name, content)
        self.git(self.rival, "push", "origin", "main")

    def run_script(self, env=None):
        return subprocess.run(["bash", str(SCRIPT), "main"], cwd=self.local,
                              env=env or self.env, text=True, capture_output=True)

    def remote_file(self, name):
        return self.git(self.remote, "show", f"main:{name}")

    def race_environment(self, mode):
        # Interpose only to insert a real rival push between the script's fetch and push.
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        wrapper = bin_dir / "git"
        wrapper.write_text('''#!/usr/bin/env bash
set -euo pipefail
if [[ "$1" == push ]]; then
    count=0
    [[ ! -f "$COUNT_FILE" ]] || read -r count < "$COUNT_FILE"
    count=$((count + 1))
    echo "$count" > "$COUNT_FILE"
    if [[ "$RACE_MODE" == always || "$count" == 1 ]]; then
        echo "$count" > "$RIVAL/catalog"
        "$REAL_GIT" -C "$RIVAL" add catalog
        "$REAL_GIT" -C "$RIVAL" commit -m "Concurrent catalog $count" >&2
        "$REAL_GIT" -C "$RIVAL" push origin main >&2
    fi
fi
exec "$REAL_GIT" "$@"
''')
        wrapper.chmod(0o755)
        return dict(self.env, PATH=f"{bin_dir}{os.pathsep}{self.env['PATH']}",
                    REAL_GIT=GIT, RIVAL=str(self.rival), RACE_MODE=mode,
                    COUNT_FILE=str(self.root / "push-count"))

    def test_push_without_concurrent_changes(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.remote_file("bundle"), "generated")

    def test_rebases_over_existing_concurrent_commit(self):
        self.advance_remote()
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.remote_file("catalog"), "concurrent")
        self.assertEqual(self.remote_file("bundle"), "generated")

    def test_retries_when_remote_advances_after_fetch(self):
        result = self.run_script(self.race_environment("once"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "push-count").read_text().strip(), "2")
        self.assertEqual(self.remote_file("catalog"), "1")
        self.assertEqual(self.remote_file("bundle"), "generated")

    def test_bounds_retries(self):
        result = self.run_script(self.race_environment("always"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("giving up after 3", result.stderr)
        self.assertEqual((self.root / "push-count").read_text().strip(), "3")
        self.assertEqual(self.remote_file("bundle"), "original")

    def test_conflict_aborts_without_pushing(self):
        self.advance_remote("bundle", "conflicting\n")
        remote_before = self.git(self.remote, "rev-parse", "main")
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refusing to push", result.stderr)
        self.assertEqual(self.git(self.remote, "rev-parse", "main"), remote_before)
        self.assertFalse((self.local / ".git/rebase-merge").exists())

    def test_other_push_rejections_are_not_retried(self):
        hook = self.remote / "hooks/pre-receive"
        hook.write_text("#!/bin/sh\necho 'Permission denied by test policy' >&2\nexit 1\n")
        hook.chmod(0o755)
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Permission denied", result.stderr)
        self.assertNotIn("attempt 2/", result.stdout)
        self.assertEqual(self.remote_file("bundle"), "original")


if __name__ == "__main__":
    unittest.main()
