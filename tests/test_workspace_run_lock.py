from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from human_agent.bootstrap.run_lock import workspace_run_lock, workspace_run_lock_paths


_LOCK_PROBE = """
import os
import sys
from pathlib import Path
from human_agent.bootstrap.run_lock import WorkspaceAlreadyRunningError, workspace_run_lock

try:
    with workspace_run_lock(Path(sys.argv[1]), sys.argv[2]):
        print('acquired', flush=True)
        os._exit(0)
except WorkspaceAlreadyRunningError as exc:
    raise SystemExit(str(exc)) from None
"""


class TestWorkspaceRunLock(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def probe(self, workspace: Path, db_path: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-c", _LOCK_PROBE, str(workspace), str(db_path)],
            capture_output=True, text=True, timeout=15, check=False,
        )

    def test_separate_processes_cannot_share_workspace_or_database(self) -> None:
        workspace = self.root / "one"
        database = self.root / "database" / "brain.db"
        second_database = self.root / "second.db"
        other_workspace = self.root / "two"
        alias = self.root / "db-alias.db"
        alias.symlink_to(database)

        with workspace_run_lock(workspace, database):
            same_workspace = self.probe(workspace, second_database)
            self.assertEqual(same_workspace.returncode, 1)
            self.assertIn("Human Agent", same_workspace.stderr)
            same_database = self.probe(other_workspace, alias)
            self.assertEqual(same_database.returncode, 1)
            self.assertIn("Human Agent", same_database.stderr)

            independent = self.probe(other_workspace, second_database)
            self.assertEqual((independent.returncode, independent.stdout.strip()), (0, "acquired"))
            # The probe exits without leaving its context. Kernel release permits a new owner.
            with workspace_run_lock(other_workspace, second_database):
                pass

        self.assertTrue(all(path.is_file() for path in workspace_run_lock_paths(workspace, database)))
        with workspace_run_lock(workspace, database):
            pass

    def test_in_memory_database_uses_the_workspace_lock(self) -> None:
        paths = workspace_run_lock_paths(self.root, ":memory:")
        self.assertEqual(len(paths), 1)
        with workspace_run_lock(self.root, ":memory:"):
            self.assertTrue(paths[0].is_file())


if __name__ == "__main__":
    unittest.main()
