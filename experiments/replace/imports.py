"""List desk files loaded in a fresh process for Replace and its two handoffs."""

import sys
from importlib import import_module
from pathlib import Path

for root in ("panels.replace", "panels.replace_ending", "opening.open_backup", "execution.job"):
    import_module(f"ethernity.app.desk.{root}")

desk = Path(sys.argv[1]).resolve() / "ethernity/app/desk"
for name, module in sorted(sys.modules.items()):
    if name.startswith("ethernity.app.desk.") and getattr(module, "__file__", None):
        print(Path(module.__file__).resolve().relative_to(desk))
