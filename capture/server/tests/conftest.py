import sys
from pathlib import Path

# Make server.py importable from the tests/ directory.
SERVER_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SERVER_DIR))
