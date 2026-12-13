import sys
from pathlib import Path

try:
    from .cli import main

    main()
except ModuleNotFoundError as e:
    if not e.name or e.name.split(".")[0] == "vod_analyzer":
        raise
    # Usually a Python other than the project's venv (e.g. plain `python` instead of .venv\Scripts\python).
    venv = Path(__file__).resolve().parent.parent / ".venv" / "Scripts" / "python.exe"
    hint = (f'Start it with the project\'s Python, from {venv.parent.parent.parent}:\n  "{venv}" -m vod_analyzer ui'
            if venv.exists() and Path(sys.executable).resolve() != venv.resolve()
            else "Install the requirements: pip install -r requirements.txt")
    sys.exit(f"Killcam didn't start: Python package '{e.name}' is missing from {sys.executable}.\n{hint}")
