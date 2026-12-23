"""Command-line entry point for SentinelAI."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from sentinelai.config import load_config
from sentinelai.db.seed import seed_database


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sentinelai", description="SentinelAI CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    seed_parser = subparsers.add_parser(
        "seed", help="Build deterministic seed.db and canaries.json"
    )
    seed_parser.add_argument(
        "--config",
        type=Path,
        default=Path("config/config.yaml"),
        help="Path to config.yaml",
    )

    args = parser.parse_args(argv)
    if args.command == "seed":
        cfg = load_config(args.config)
        summary = seed_database(cfg)
        print(
            f"Seeded {summary['seed_db']} and {summary['canaries_path']} "
            f"(users={summary['users']}, customers={summary['customers']}, "
            f"employees={summary['employees']}, hr_records={summary['hr_records']}, "
            f"documents={summary['documents']}, canaries={summary['canaries']})"
        )
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
