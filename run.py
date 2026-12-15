import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from connector_demo.runtime.cli import main


if __name__ == "__main__":
    raise SystemExit(main())
