from __future__ import annotations

import argparse
import json
import sys

from .errors import CoreError
from .executor import execute, preflight
from .workspace import resolve_in_workspace


def main() -> None:
    parser = argparse.ArgumentParser(prog="gqai-execute")
    parser.add_argument("execution_table")
    parser.add_argument("video")
    parser.add_argument("output")
    parser.add_argument("--backend", default="auto")
    parser.add_argument(
        "--preflight",
        action="store_true",
        help="validate routing and runtime without rendering",
    )
    args = parser.parse_args()
    try:
        operation = preflight if args.preflight else execute
        report = operation(
            resolve_in_workspace(
                args.execution_table,
                must_exist=True,
                must_be_file=True,
            ),
            resolve_in_workspace(args.video, must_exist=True, must_be_file=True),
            resolve_in_workspace(args.output),
            backend=args.backend,
        )
    except CoreError as exc:
        print(
            json.dumps(
                {"status": "failed", "error": exc.to_dict()},
                ensure_ascii=False,
                indent=2,
            ),
            file=sys.stderr,
        )
        raise SystemExit(2) from exc
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
