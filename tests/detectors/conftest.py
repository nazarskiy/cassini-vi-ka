import sys
from pathlib import Path

# Lets the detector tests `from synth import ...` without a package under tests/.
sys.path.insert(0, str(Path(__file__).parent))
