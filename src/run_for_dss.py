"""Machine-readable, single-DS pipeline entry point for the evaluation worker."""

import argparse
import json
import logging
import os
from pathlib import Path

from src.google_places_client import PlacesRequestBudgetExceeded
from src.main import execute_pipeline


def _positive_limit(value: str) -> int:
    limit = int(value)
    if limit < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return limit


def progress_reporter(path: Path):
    temporary = path.with_suffix(".tmp")
    enabled = True

    def report(stage: str, **details) -> None:
        nonlocal enabled
        if enabled:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                temporary.write_text(json.dumps({"stage": stage, **details}), encoding="utf-8")
                temporary.replace(path)
            except OSError:
                enabled = False
                logging.getLogger(__name__).warning("Could not write collection progress. Collection will continue.")

    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ds-id", required=True)
    parser.add_argument("--gn-boundary", required=True)
    parser.add_argument("--ds-boundary", required=True)
    parser.add_argument("--receipt", required=True, type=Path)
    parser.add_argument("--progress-file", type=Path)
    parser.add_argument("--places-request-limit", type=_positive_limit,
                        default=os.environ.get("DSS_GOOGLE_PLACES_REQUEST_LIMIT") or None)
    args = parser.parse_args()

    try:
        pipeline_run_id = execute_pipeline(
            args.ds_id, resume=False, db_export=True, strict=True,
            gn_boundary=args.gn_boundary, ds_boundary=args.ds_boundary,
            places_request_limit=args.places_request_limit,
            progress=progress_reporter(args.progress_file) if args.progress_file is not None else None,
        )
    except PlacesRequestBudgetExceeded as exc:
        parser.exit(20, f"{exc}\n")
    args.receipt.write_text(
        json.dumps({"ds_id": args.ds_id, "pipeline_run_id": pipeline_run_id}),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
