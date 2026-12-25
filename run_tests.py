"""The test run /update does: `python -m unittest discover -s tests`, plus a progress file.

    python run_tests.py [--progress FILE] [--dump-after SEC]

Output and exit code are the same as unittest's. With --progress, every test writes a line
when it starts ("S <id>") and when it ends ("E <id> <seconds>"), so when the run is killed
for taking too long, /update can tell which test was still running and which were slow.
--dump-after writes the stack of every thread to FILE.stack after SEC seconds (the run goes
on), which shows where a hung test is waiting.
"""

from __future__ import annotations

import argparse
import faulthandler
import sys
import time
import unittest
from pathlib import Path
from typing import IO


def make_result_class(progress: IO[str] | None) -> type[unittest.TextTestResult]:
    class ProgressResult(unittest.TextTestResult):
        def startTest(self, test: unittest.TestCase) -> None:  # noqa: N802
            self._started = time.monotonic()
            if progress is not None:
                progress.write(f"S {test.id()}\n")
                progress.flush()
            super().startTest(test)

        def stopTest(self, test: unittest.TestCase) -> None:  # noqa: N802
            super().stopTest(test)
            if progress is not None:
                progress.write(f"E {test.id()} {time.monotonic() - self._started:.2f}\n")
                progress.flush()

    return ProgressResult


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--progress", type=Path)
    parser.add_argument("--dump-after", type=float, default=0.0)
    parser.add_argument("--start", default="tests")
    args = parser.parse_args(argv)

    progress = stack = None
    if args.progress is not None:
        args.progress.parent.mkdir(parents=True, exist_ok=True)
        progress = args.progress.open("w", encoding="utf-8")
        if args.dump_after > 0:
            stack = args.progress.with_name(args.progress.name + ".stack").open("w", encoding="utf-8")
            faulthandler.dump_traceback_later(args.dump_after, exit=False, file=stack)
    try:
        suite = unittest.defaultTestLoader.discover(args.start)
        runner = unittest.TextTestRunner(resultclass=make_result_class(progress))
        result = runner.run(suite)
        return 0 if result.wasSuccessful() else 1
    finally:
        if stack is not None:
            faulthandler.cancel_dump_traceback_later()
            stack.close()
        if progress is not None:
            progress.close()


if __name__ == "__main__":
    sys.exit(main())
