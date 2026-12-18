"""Build the JarvisMCP package to give to someone else: python scripts/build_jarvismcp.py OUTPUT_FOLDER

Needs Go, for the WhatsApp bridge. Nothing from data/ or a WhatsApp store goes in.
"""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "jarvismcp"


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    output = Path(sys.argv[1]).resolve()
    program = PACKAGE / "vendor" / "whatsapp" / "bin" / "whatsapp-bridge.exe"
    program.parent.mkdir(parents=True, exist_ok=True)
    # -trimpath keeps this computer's folder names, and so the user's name, out of the program.
    subprocess.run(
        ["go", "build", "-trimpath", "-ldflags", "-s -w", "-o", str(program), "."],
        cwd=ROOT / "whatsapp-mcp" / "whatsapp-bridge", env={**os.environ, "CGO_ENABLED": "0"}, check=True,
    )
    with tempfile.TemporaryDirectory() as folder:  # building in place would leave files in the repository
        source = Path(folder) / "jarvismcp"
        shutil.copytree(PACKAGE, source, ignore=shutil.ignore_patterns("__pycache__", "tests", "build", "*.egg-info"))
        subprocess.run(
            [sys.executable, "-m", "pip", "wheel", str(source), "--no-deps", "-q", "-w", str(output)], check=True
        )
    print(f"Built into {output}")


if __name__ == "__main__":
    main()
