"""Build outside the checkout and import the installed distribution in isolation."""

import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class WheelTests(unittest.TestCase):
    def test_staged_wheel_is_self_contained_and_import_is_inert(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            project = work / "project"
            shutil.copytree(
                ROOT / "src/unreal_assistant",
                project / "src/unreal_assistant",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
            for name in ("pyproject.toml", "README.md", "LICENSE", "NOTICE"):
                shutil.copyfile(ROOT / name, project / name)
            self.run_python(
                project, "-c", "from setuptools.build_meta import build_wheel; build_wheel('dist')"
            )
            (wheel,) = (project / "dist").glob("*.whl")
            self.assertEqual(wheel.name, "unreal_assistant-0.1.0-py3-none-any.whl")
            with zipfile.ZipFile(wheel) as package:
                self.assertIsNone(package.testzip())
                for name in package.namelist():
                    self.assertTrue(
                        name.startswith(("unreal_assistant/", "unreal_assistant-0.1.0.dist-info/")),
                        name,
                    )
                    if name.startswith("unreal_assistant/"):
                        self.assertTrue(name.endswith(".py"), name)
            self.run_python(
                work,
                "-m",
                "pip",
                "--isolated",
                "--disable-pip-version-check",
                "--no-cache-dir",
                "install",
                "--no-index",
                "--no-deps",
                "--no-compile",
                "--target",
                "stage",
                str(wheel),
            )
            self.run_python(
                work,
                "-S",
                "-c",
                """
import importlib.metadata
import importlib.resources
import runpy
import sys
sys.path.insert(0, 'stage')
import unreal_assistant as package
assert package.__version__ == '0.1.0'
assert package.WEB_RELEASE.version == '0.1.11'
assert package.web_release('dcc-assistant-web-0.1.10.zip').version == '0.1.10'
assert package.web_release('dcc-assistant-web-0.1.9.zip').version == '0.1.9'
assert package.web_release('dcc-assistant-web-0.1.8.zip').version == '0.1.8'
assert package.web_release('dcc-assistant-web-0.1.7.zip').version == '0.1.7'
assert package.web_release('dcc-assistant-web-0.1.1.zip').version == '0.1.1'
assert package.web_release('dcc-assistant-web-0.1.0.zip').version == '0.1.0'
assert importlib.metadata.requires('unreal-assistant') == ['dcc-assistant-host==0.1.0']
hook = importlib.resources.files(package) / 'resources/Content/Python/dcc_buddy_unreal.py'
plugin = runpy.run_path(str(hook))
assert callable(plugin['startup'])
plugin['shutdown']()
package.unregister()
for name in ('unreal', 'dcc_mcp_unreal', 'dcc_assistant_host', 'auroraview', 'PySide6'):
    assert name not in sys.modules, name
""",
            )

    def run_python(self, directory, *args):
        result = subprocess.run(
            [sys.executable, "-B", "-I", *args],
            cwd=directory,
            check=False,
            capture_output=True,
            text=True,
            timeout=90,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
