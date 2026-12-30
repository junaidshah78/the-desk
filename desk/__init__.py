"""The Desk: a six-role AI day-trading desk on a simulated paper wallet with free real-time data.

Scout -> News -> Chart -> Skeptic -> Sizer -> Executor, plus a Manager that
runs every open trade (breakeven, trailing stop, time stop, flat by the close).
"""

import os as _os

# One math thread is plenty for this workload and avoids OpenBLAS out-of-memory crashes on busy PCs.
for _v in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    _os.environ.setdefault(_v, "1")

__version__ = "1.2.0"
