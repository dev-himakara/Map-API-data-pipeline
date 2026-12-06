"""Machine-readable, single-DS pipeline entry point for the evaluation worker."""

import argparse
import json
from pathlib import Path

from src.main import execute_pipeline


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ds-id", required=True)
    parser.add_argument("--gn-boundary", required=True)
    parser.add_argument("--ds-boundary", required=True)
    parser.add_argument("--receipt", required=True, type=Path)
    args = parser.parse_args()

    pipeline_run_id = execute_pipeline(
        args.ds_id, resume=False, db_export=True, strict=True,
        gn_boundary=args.gn_boundary, ds_boundary=args.ds_boundary,
    )
    args.receipt.write_text(
        json.dumps({"ds_id": args.ds_id, "pipeline_run_id": pipeline_run_id}),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
