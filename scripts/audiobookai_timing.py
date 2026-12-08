"""Wall-clock stage measurements for a single converter process."""
from collections import defaultdict
from contextlib import contextmanager
from functools import wraps
import time

_totals = defaultdict(float)
_counts = defaultdict(int)


@contextmanager
def measure(stage):
    started = time.perf_counter()
    try:
        yield
    finally:
        _totals[stage] += time.perf_counter() - started
        _counts[stage] += 1


def timed(stage):
    def decorate(function):
        @wraps(function)
        def call(*args, **kwargs):
            with measure(stage):
                return function(*args, **kwargs)
        return call
    return decorate


def report():
    """Print cumulative wall time, including failed attempts, to the job log."""
    if _totals:
        print('Generation stage timings (wall-clock seconds; nested stages overlap):', flush=True)
        for stage, seconds in _totals.items():
            count = _counts[stage]
            print(f'  {stage}: {seconds:.3f}s total / {count} calls '
                  f'/ {seconds / count:.3f}s average', flush=True)
