"""Tests for load_docs.py, which start.bat runs when test_docs/ has files."""

import os
import subprocess
import sys
from pathlib import Path


def test_the_database_setting_in_env_file_is_read_before_it_is_needed():
    # db/postgres.py reads DATABASE_URL when it is imported, and importing
    # config is what loads .env. In the wrong order the setting was empty and
    # the script failed as soon as test_docs/ had a file. A fresh interpreter,
    # because both modules are already imported in this one; load_dotenv is
    # replaced, so no real .env or database is involved.
    code = (
        "import os, dotenv\n"
        "dotenv.load_dotenv = lambda *a, **k: os.environ.setdefault('DATABASE_URL', 'postgresql://from-env-file/x')\n"
        "import load_docs\n"
        "from db import postgres\n"
        "print(postgres.DATABASE_URL)\n"
    )
    env = {k: v for k, v in os.environ.items() if k != "DATABASE_URL"}
    out = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parent.parent, env=env,
                         capture_output=True, text=True, timeout=120)
    assert out.stdout.strip().endswith("postgresql://from-env-file/x"), out.stdout + out.stderr
