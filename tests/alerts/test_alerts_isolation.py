"""The alert service must remain independent from the layer's private package."""

import ast
import subprocess
import sys
from pathlib import Path


def test_alertsapp_never_imports_seclayer():
    root = Path(__file__).parents[2] / "src" / "alertsapp"
    for path in root.glob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert not (node.module == "seclayer" or (node.module or "").startswith("seclayer."))
            if isinstance(node, ast.Import):
                assert all(alias.name != "seclayer" and not alias.name.startswith("seclayer.") for alias in node.names)
    subprocess.run([sys.executable, "-I", "-c", "import sys, alertsapp.app, alertsapp.__main__; assert not [m for m in sys.modules if m == 'seclayer' or m.startswith('seclayer.')]"] , check=True)
