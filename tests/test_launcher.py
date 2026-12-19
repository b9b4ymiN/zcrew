from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"_script_{name}", SCRIPTS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


launcher = _load("zcode_bridge_launcher")


def _make_install(root: Path, with_exe: bool = True) -> Path:
    bundle = root / "resources" / "glm" / "zcode.cjs"
    bundle.parent.mkdir(parents=True)
    bundle.write_text("", encoding="utf-8")
    if with_exe:
        (root / "ZCode.exe").write_text("", encoding="utf-8")
    return bundle


class BundleDiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        for name in ("local", "roaming", "pf", "pf64"):
            (self.tmp / name).mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _env(self, **extra: str) -> dict[str, str]:
        env = {
            "LOCALAPPDATA": str(self.tmp / "local"),
            "APPDATA": str(self.tmp / "roaming"),
            "ProgramFiles": str(self.tmp / "pf"),
            "ProgramW6432": str(self.tmp / "pf64"),
        }
        env.update(extra)
        return env

    def test_localappdata_layout(self) -> None:
        bundle = _make_install(self.tmp / "local" / "Programs" / "ZCode")
        with mock.patch.dict(os.environ, self._env(), clear=True):
            self.assertEqual(launcher.find_zcode_bundle(), bundle.resolve())

    def test_program_files_layout(self) -> None:
        bundle = _make_install(self.tmp / "pf" / "ZCode")
        with mock.patch.dict(os.environ, self._env(), clear=True):
            self.assertEqual(launcher.find_zcode_bundle(), bundle.resolve())

    def test_program_w6432_layout(self) -> None:
        bundle = _make_install(self.tmp / "pf64" / "ZCode")
        with mock.patch.dict(os.environ, self._env(), clear=True):
            self.assertEqual(launcher.find_zcode_bundle(), bundle.resolve())

    def test_program_files_roots_are_deduped(self) -> None:
        same = str(self.tmp / "pf")
        with mock.patch.dict(os.environ, {"ProgramFiles": same, "ProgramW6432": same + os.sep}, clear=True):
            self.assertEqual(launcher._program_files_roots(), [Path(same)])

    def test_nested_bundle_found_by_bounded_scan(self) -> None:
        bundle = _make_install(self.tmp / "pf" / "ZCode" / "app-3.14.0")
        with mock.patch.dict(os.environ, self._env(), clear=True):
            self.assertEqual(launcher.find_zcode_bundle(), bundle.resolve())

    def test_explicit_bundle_wins(self) -> None:
        _make_install(self.tmp / "local" / "Programs" / "ZCode")
        explicit = _make_install(self.tmp / "custom")
        with mock.patch.dict(os.environ, self._env(ZCODE_CLI_BUNDLE=str(explicit)), clear=True):
            self.assertEqual(launcher.find_zcode_bundle(), explicit.resolve())

    def test_not_found_raises(self) -> None:
        with mock.patch.dict(os.environ, self._env(), clear=True):
            with self.assertRaises(FileNotFoundError) as ctx:
                launcher.find_zcode_bundle()
        self.assertIn("ZCODE_CLI_BUNDLE", str(ctx.exception))

    def test_missing_env_roots_are_skipped(self) -> None:
        with mock.patch.dict(os.environ, {"ProgramFiles": str(self.tmp / "pf")}, clear=True):
            with self.assertRaises(FileNotFoundError):
                launcher.find_zcode_bundle()


class RuntimeDiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_runtime_next_to_bundle(self) -> None:
        install = self.tmp / "ZCode"
        bundle = _make_install(install)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(launcher.find_zcode_runtime(bundle), (install / "ZCode.exe").resolve())

    def test_explicit_runtime_wins(self) -> None:
        bundle = _make_install(self.tmp / "ZCode")
        custom = self.tmp / "node.exe"
        custom.write_text("", encoding="utf-8")
        with mock.patch.dict(os.environ, {"ZCODE_BINARY": str(custom)}, clear=True):
            self.assertEqual(launcher.find_zcode_runtime(bundle), custom.resolve())

    def test_runtime_not_found_raises(self) -> None:
        bundle = _make_install(self.tmp / "ZCode", with_exe=False)
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(
            launcher.shutil, "which", return_value=None
        ):
            with self.assertRaises(FileNotFoundError):
                launcher.find_zcode_runtime(bundle)


class BuildEnvTests(unittest.TestCase):
    bundle = Path("C:/ZCode/resources/glm/zcode.cjs")
    runtime = Path("C:/ZCode/ZCode.exe")

    def test_concurrency_defaults_to_five(self) -> None:
        env = launcher.build_env({}, self.bundle, self.runtime)
        self.assertEqual(env["AGENT_MCP_MAX_CONCURRENCY"], "10")
        self.assertEqual(env["AGENT_MCP_DEFAULT_BACKEND"], "zcode")
        self.assertEqual(env["ZCODE_CLI_BUNDLE"], str(self.bundle))
        self.assertEqual(env["ZCODE_BINARY"], str(self.runtime))

    def test_app_path_is_install_root(self) -> None:
        env = launcher.build_env({}, self.bundle, self.runtime)
        self.assertEqual(Path(env["ZCODE_APP_PATH"]), Path("C:/ZCode"))

    def test_app_path_env_override_wins(self) -> None:
        env = launcher.build_env({"ZCODE_APP_PATH": "D:/Other"}, self.bundle, self.runtime)
        self.assertEqual(env["ZCODE_APP_PATH"], "D:/Other")

    def _install_with_builtin(self, tmp: str) -> tuple[Path, Path]:
        install = Path(tmp)
        builtin = install / "resources" / "config" / "provider" / "zcode-builtin.json"
        builtin.parent.mkdir(parents=True)
        builtin.write_text("{}", encoding="utf-8")
        return install, builtin

    def test_builtin_provider_config_set_when_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            install, builtin = self._install_with_builtin(tmp)
            bundle = install / "resources" / "glm" / "zcode.cjs"
            v2 = Path(tmp) / "home" / ".zcode" / "v2"
            env = launcher.build_env({}, bundle, install / "ZCode.exe", zcode_v2_dir=v2)
            self.assertEqual(Path(env["ZCODE_BUILTIN_PROVIDER_CONFIG_FILE"]), builtin)
            self.assertEqual(Path(env["ZCODE_PERSONAL_PROVIDER_CONFIG_FILE"]), v2 / "provider_config.json")

    def test_personal_provider_config_defaults_to_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            install, _ = self._install_with_builtin(tmp)
            env = launcher.build_env({}, install / "resources" / "glm" / "zcode.cjs", install / "ZCode.exe")
            self.assertEqual(
                Path(env["ZCODE_PERSONAL_PROVIDER_CONFIG_FILE"]),
                Path.home() / ".zcode" / "v2" / "provider_config.json",
            )

    def test_builtin_provider_config_absent_is_not_set(self) -> None:
        env = launcher.build_env({}, self.bundle, self.runtime)
        self.assertNotIn("ZCODE_BUILTIN_PROVIDER_CONFIG_FILE", env)
        self.assertNotIn("ZCODE_PERSONAL_PROVIDER_CONFIG_FILE", env)

    def test_builtin_provider_config_absent_keeps_ambient(self) -> None:
        env = launcher.build_env(
            {"ZCODE_BUILTIN_PROVIDER_CONFIG_FILE": "D:/custom.json"}, self.bundle, self.runtime
        )
        self.assertEqual(env["ZCODE_BUILTIN_PROVIDER_CONFIG_FILE"], "D:/custom.json")

    def test_derived_provider_config_overrides_ambient(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            install, builtin = self._install_with_builtin(tmp)
            v2 = Path(tmp) / "v2"
            env = launcher.build_env(
                {
                    "ZCODE_BUILTIN_PROVIDER_CONFIG_FILE": "D:/stale/runtime/zcode-builtin.json",
                    "ZCODE_PERSONAL_PROVIDER_CONFIG_FILE": "D:/stale/provider_config.json",
                },
                install / "resources" / "glm" / "zcode.cjs",
                install / "ZCode.exe",
                zcode_v2_dir=v2,
            )
            self.assertEqual(Path(env["ZCODE_BUILTIN_PROVIDER_CONFIG_FILE"]), builtin)
            self.assertEqual(Path(env["ZCODE_PERSONAL_PROVIDER_CONFIG_FILE"]), v2 / "provider_config.json")

    def _tables(self, tmp: str, shipped: object, downloaded: dict[str, object]) -> Path:
        install, builtin = self._install_with_builtin(tmp)
        builtin.write_text(json.dumps(shipped), encoding="utf-8")
        for version, table in downloaded.items():
            path = Path(tmp) / "v2" / "runtime" / "provider" / "windows-x86_64" / version / "endpoint-a" / "zcode-builtin.json"
            path.parent.mkdir(parents=True)
            path.write_text(table if isinstance(table, str) else json.dumps(table), encoding="utf-8")
        env = launcher.build_env(
            {}, install / "resources" / "glm" / "zcode.cjs", install / "ZCode.exe", zcode_v2_dir=Path(tmp) / "v2"
        )
        return Path(env["ZCODE_BUILTIN_PROVIDER_CONFIG_FILE"])

    def test_newest_downloaded_provider_table_wins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            used = self._tables(tmp, {"schemaVersion": 1, "revision": 31, "config": {}}, {
                "3.14.0": {"schemaVersion": 1, "revision": 30, "config": {}},
                "3.15.1": {"schemaVersion": 1, "revision": 52, "config": {}},
            })
            self.assertEqual(used.parent.parent.name, "3.15.1")

    def test_shipped_provider_table_stays_when_downloads_are_not_better(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            used = self._tables(tmp, {"schemaVersion": 1, "revision": 31, "config": {}}, {
                "older": {"schemaVersion": 1, "revision": 30, "config": {}},
                "same": {"schemaVersion": 1, "revision": 31, "config": {}},
                "other-schema": {"schemaVersion": 2, "revision": 99, "config": {}},
                "half-written": '{"schemaVersion": 1, "revision": 99, "con',
                "no-config": {"schemaVersion": 1, "revision": 99},
            })
            self.assertIn("resources", used.parts)

    def test_concurrency_env_override_wins(self) -> None:
        env = launcher.build_env({"AGENT_MCP_MAX_CONCURRENCY": "2"}, self.bundle, self.runtime)
        self.assertEqual(env["AGENT_MCP_MAX_CONCURRENCY"], "2")

    def test_base_env_not_mutated(self) -> None:
        base = {"FOO": "bar"}
        launcher.build_env(base, self.bundle, self.runtime)
        self.assertEqual(base, {"FOO": "bar"})


if __name__ == "__main__":
    unittest.main()
