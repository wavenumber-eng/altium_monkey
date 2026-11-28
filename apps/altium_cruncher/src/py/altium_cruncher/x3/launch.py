"""Launch the development X3 filesystem activity with an explicit host and assets."""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
import webbrowser

from altium_cruncher.contracts.generated.public import decode_contract


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--host", type=Path, required=True)
    parser.add_argument("--assets", type=Path, required=True)
    activity = parser.add_mutually_exclusive_group()
    activity.add_argument(
        "--schematic", help="SchDoc path relative to the granted root"
    )
    activity.add_argument("--project", help="PrjPcb path relative to the granted root")
    arguments = parser.parse_args()
    command = [
        str(arguments.host.resolve()),
        "--root",
        str(arguments.root.resolve()),
        "--assets",
        str(arguments.assets.resolve()),
    ]
    if arguments.schematic:
        command.extend(["--python", sys.executable, "--schematic", arguments.schematic])
    elif arguments.project:
        command.extend(["--python", sys.executable, "--project", arguments.project])
    try:
        with subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE
        ) as process:
            try:
                assert process.stdout is not None
                executor = ThreadPoolExecutor(max_workers=1)
                try:
                    line = executor.submit(process.stdout.readline).result(timeout=30)
                finally:
                    executor.shutdown(wait=False)
                bootstrap = decode_contract("x3_bootstrap", json.loads(line))
                if not webbrowser.open(bootstrap["frontend_url"]):
                    print(bootstrap["frontend_url"], flush=True)
                return process.wait()
            finally:
                if process.stdin is not None:
                    process.stdin.close()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, TimeoutError) as error:
        print(f"X3 launch failed: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
