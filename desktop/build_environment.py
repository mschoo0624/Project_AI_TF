"""Shared paths and dependency checks for preparation and desktop packaging."""
from pathlib import Path

DESKTOP = Path(__file__).resolve().parent
ROOT = DESKTOP.parent

def check_npm_dependencies(root=ROOT):
    """Catch omitted development dependencies before preparing the legal index."""
    required = {'desktop': ('@electron/packager', 'electron'),
                'frontend': ('typescript', 'vite')}
    errors = []
    for folder, packages in required.items():
        missing = [name for name in packages
                   if not (root / folder / 'node_modules' / name / 'package.json').is_file()]
        if missing:
            errors.append(f"{folder}: missing {', '.join(missing)}. "
                          f"Run from the repository root: npm --prefix {folder} ci --include=dev")
    if errors:
        raise RuntimeError('\n'.join(errors))

