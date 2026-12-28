"""
setup_docling.py - installs Docling (better reading of PDF tables) in its own folder.

    python setup_docling.py D:/archiva-docling

Then add the line it prints to .env and restart the backend. Without this the
app works as before, with the quick reading only. Needs about 2.5 GB of disk
space; safe to run again if it was interrupted.
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        sys.exit(__doc__)
    folder = Path(sys.argv[1]).expanduser().resolve()
    if folder == ROOT or ROOT in folder.parents:
        sys.exit("Choose a folder outside the project, so it never ends up in git.")

    # Imported late: config reads .env, which --help should not need.
    from ingestion.docling_jobs import docling_python, reader_command, reader_environment

    folder.mkdir(parents=True, exist_ok=True)
    python = docling_python(str(folder))
    if not Path(python).exists():
        print(f"1/3  Making a Python environment in {folder}", flush=True)
        subprocess.run([sys.executable, "-m", "venv", str(folder / "venv")], check=True)
    print("2/3  Installing Docling (about 1.6 GB, this takes a few minutes)", flush=True)
    subprocess.run([python, "-m", "pip", "install", "--disable-pip-version-check", "--quiet",
                    "-r", str(ROOT / "requirements-docling.txt")], check=True)
    print("3/3  Downloading its models (about 500 MB)", flush=True)
    subprocess.run(reader_command(str(folder), "--download"),
                   env=reader_environment(str(folder), online=True), check=True)
    print(f"\nDone. Add this line to .env and restart the backend:\nDOCLING_DIR={folder.as_posix()}")


if __name__ == "__main__":
    main()
