
import os
import sys
import json
import argparse
from pathlib import Path
from datetime import datetime
from uuid import UUID


BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BASE_DIR.parent
REPORT_DIR = BASE_DIR / "reports"

sys.path.insert(0, str(PROJECT_ROOT))

from gateway.db import connect, Evaluation


ALLOWED_MODELS = {
    "groq-fast",
    "gemini-balanced"
}


def load_environment():
    env_path = PROJECT_ROOT / ".env"

    if not env_path.exists():
        raise FileNotFoundError(".env file not found")

    for raw in env_path.read_text(
        encoding="utf-8"
    ).splitlines():

        line = raw.strip()

        if not line or line.startswith("#"):
            continue

        if "=" not in line:
            continue

        key, value = line.split("=", 1)

        key = key.strip()
        value = value.strip()

        if value and not os.getenv(key):
            os.environ[key] = value


def validate_report(report):
    required = {
        "run_id",
        "model",
        "created_at",
        "dataset",
        "planned_tests",
        "skipped_tests",
        "stopped_early",
        "summary",
        "results"
    }

    if not isinstance(report, dict):
        raise ValueError("Invalid report structure")

    if not required.issubset(report):
        raise ValueError("Missing required report fields")

    run_id = report["run_id"]

    if not isinstance(run_id, str):
        raise ValueError("Invalid run ID")

    if len(run_id) != 32 or UUID(run_id).hex != run_id:
        raise ValueError("Invalid run ID")

    if report["model"] not in ALLOWED_MODELS:
        raise ValueError("Unsupported evaluation model")

    timestamp = datetime.fromisoformat(
        report["created_at"]
    )

    if timestamp.tzinfo is None:
        raise ValueError("Missing timestamp timezone")

    if len(report["created_at"]) > 40:
        raise ValueError("Timestamp too long")

    summary = report["summary"]
    results = report["results"]

    if not isinstance(summary, dict):
        raise ValueError("Invalid evaluation summary")

    if not isinstance(results, list) or not results:
        raise ValueError("Empty or invalid results")

    if summary["attempted_tests"] != len(results):
        raise ValueError("Incorrect attempted test count")

    if any(
        type(item.get("pass")) is not bool
        for item in results
    ):
        raise ValueError("Invalid pass status")

    passed = sum(item["pass"] for item in results)

    if summary["passed"] != passed:
        raise ValueError("Incorrect passed test count")

    if summary["failed"] != len(results) - passed:
        raise ValueError("Incorrect failed test count")

    if (
        report["planned_tests"]
        != len(results) + report["skipped_tests"]
    ):
        raise ValueError("Incorrect planned test count")

    if any(
        item.get("model") != report["model"]
        for item in results
    ):
        raise ValueError("Inconsistent report model")

    return True


def load_reports():
    paths = sorted(REPORT_DIR.glob("*.json"))

    if not paths:
        raise RuntimeError("No evaluation reports found")

    reports = []

    for path in paths:
        with path.open("r", encoding="utf-8") as file:
            report = json.load(file)

        validate_report(report)

        reports.append(report)

        print(
            f"[VALID] {path.name} | "
            f"{report['model']}"
        )

    return reports


def prepare_result(report):
    summary = report["summary"]

    return {
        "type": "live_evaluation",
        "schema_version": 1,
        "passed": summary["passed"],
        "total": summary["attempted_tests"],
        "tests": [
            {
                "case": item["test_id"],
                "pass": item["pass"],
                "latency_ms": item.get("latency_ms")
            }
            for item in report["results"]
        ],
        "note": (
            "Live LLM evaluation using deterministic "
            "grading on a controlled dataset."
        ),
        "report": report
    }


def import_reports(reports):
    load_environment()

    database_url = os.getenv("DATABASE_URL")

    if not database_url:
        raise RuntimeError("DATABASE_URL is missing")

    if not database_url.startswith(
        ("postgres://", "postgresql://",
         "postgresql+psycopg://")
    ):
        raise RuntimeError(
            "PostgreSQL connection required"
        )

    engine, Session = connect(database_url)

    imported = 0
    skipped = 0

    try:
        if engine.dialect.name != "postgresql":
            raise RuntimeError(
                "Refusing to import into a non-PostgreSQL database"
            )

        from sqlalchemy.dialects.postgresql import insert

        with Session.begin() as session:

            for report in reports:

                result = prepare_result(report)

                statement = insert(
                    Evaluation.__table__
                ).values(
                    id=report["run_id"],
                    model=report["model"],
                    result=json.dumps(
                        result,
                        ensure_ascii=False
                    ),
                    created=report["created_at"]
                ).on_conflict_do_nothing(
                    index_elements=["id"]
                ).returning(
                    Evaluation.__table__.c.id
                )

                inserted_id = session.execute(
                    statement
                ).scalar_one_or_none()

                if inserted_id is None:
                    existing = session.get(
                        Evaluation, report["run_id"]
                    )

                    if (
                        existing is None
                        or existing.model != report["model"]
                        or json.loads(existing.result) != result
                    ):
                        raise RuntimeError(
                            "Conflicting evaluation run ID"
                        )

                    print(
                        "[SKIPPED] Already imported:",
                        report["model"]
                    )

                    skipped += 1
                    continue

                imported += 1

                print(
                    "[STAGED] New report:",
                    report["model"]
                )

        print("\nDatabase transaction committed.")
        print("Reports imported:", imported)
        print("Duplicates skipped:", skipped)
        print("Total processed:", imported + skipped)

    finally:
        engine.dispose()


def main():
    parser = argparse.ArgumentParser()

    mode = parser.add_mutually_exclusive_group(
        required=True
    )

    mode.add_argument(
        "--dry-run",
        action="store_true"
    )

    mode.add_argument(
        "--apply",
        action="store_true"
    )

    args = parser.parse_args()

    reports = load_reports()

    if args.dry_run:
        print("\nReports validated:", len(reports))
        print("Database writes: 0")
        print("Dry run completed successfully.")
        return

    import_reports(reports)


if __name__ == "__main__":
    main()
