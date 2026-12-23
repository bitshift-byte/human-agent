from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


def _load_prepare_sidecar():
    path = Path(__file__).resolve().parents[1] / "desktop" / "scripts" / "prepare_sidecar.py"
    spec = importlib.util.spec_from_file_location("prepare_sidecar", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class PrepareSidecarCargoFixturesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.module = _load_prepare_sidecar()

    def test_for_cargo_test_stages_launcher_engine_and_frontend_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tauri = root / "desktop" / "src-tauri"
            tauri.mkdir(parents=True)
            (tauri / "launcher.rs").write_text(
                'fn main() { println!("fixture"); }\n',
                encoding="utf-8",
            )
            engine = tauri / "engine"
            frontend = root / "web" / "dist"
            with (
                mock.patch.object(self.module, "ROOT", root),
                mock.patch.object(self.module, "TAURI", tauri),
                mock.patch.object(self.module, "ENGINE", engine),
            ):
                self.module.stage_cargo_test_fixtures("x86_64-unknown-linux-gnu")

            binary = tauri / "binaries" / "human-agent-engine-x86_64-unknown-linux-gnu"
            self.assertTrue(binary.is_file())
            self.assertTrue(os.access(binary, os.X_OK))
            self.assertTrue(self.module.is_cargo_test_engine(engine))
            self.assertTrue((frontend / "index.html").is_file())

    def test_cargo_test_engine_marker_is_distinct_from_full_stage_marker(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            engine = Path(directory) / "engine"
            engine.mkdir()
            (engine / self.module.CARGO_TEST_MARKER).write_text("cargo-test\n", encoding="utf-8")
            self.assertTrue(self.module.is_cargo_test_engine(engine))
            (engine / self.module.MARKER).write_text("{}", encoding="utf-8")
            self.assertFalse(self.module.is_cargo_test_engine(engine))


if __name__ == "__main__":
    unittest.main()
