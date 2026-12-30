"""Write two small sample backups: one clean, one with a planted problem for every check.

    python examples/make_sample.py [output folder]
"""

import sys
from pathlib import Path

from gwbkit.samples import broken, clean, write

out = Path(sys.argv[1] if len(sys.argv) > 1 else "examples")
out.mkdir(parents=True, exist_ok=True)
write(clean(), out / "sample-clean.gwbk")
write(broken(), out / "sample-with-problems.gwbk")
print(f"Wrote sample-clean.gwbk and sample-with-problems.gwbk to {out}")
