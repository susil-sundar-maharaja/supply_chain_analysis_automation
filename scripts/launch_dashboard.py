#!/usr/bin/env python3
"""Desktop entry bootstrap: always use this checkout's virtual environment."""
import os
from pathlib import Path
import sys

project = Path(__file__).resolve().parents[1]
python = project / '.venv/bin/python'
if Path(sys.prefix) != project / '.venv':
    if not python.is_file():
        import subprocess
        subprocess.run(['zenity', '--error', '--text',
            'Supply Chain Analytics needs its existing project virtual environment.'], check=False)
        raise SystemExit(2)
    os.execv(str(python), [str(python), str(Path(__file__).resolve()), *sys.argv[1:]])
sys.path.insert(0, str(project / 'src'))
from supply_chain_analytics.dashboard.desktop import main
raise SystemExit(main())
