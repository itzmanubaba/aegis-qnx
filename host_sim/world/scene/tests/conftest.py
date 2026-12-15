import sys
from pathlib import Path

HOST_SIM = Path(__file__).resolve().parents[3]
if str(HOST_SIM) not in sys.path:
    sys.path.insert(0, str(HOST_SIM))
