
import json
from pathlib import Path
from datetime import datetime, timezone


BASE_DIR = Path(__file__).resolve().parent
REPORT_DIR = BASE_DIR / "reports"
OUTPUT_PATH = BASE_DIR / "comparison.json"

REQUIRED_MODELS = {
    "groq-fast",
    "gemini-balanced"
}


def load_reports():
    reports = {}

    for path in REPORT_DIR.glob("*.json"):
        with path.open("r", encoding="utf-8") as file:
            report = json.load(file)

        model = report.get("model")

        if model not in REQUIRED_MODELS:
            continue

        if report.get("stopped_early"):
            continue

        if report.get("skipped_tests") != 0:
            continue

        current = reports.get(model)

        if (
            current is None
            or report["created_at"] > current["created_at"]
        ):
            reports[model] = report

    missing = REQUIRED_MODELS - reports.keys()

    if missing:
        raise RuntimeError(
            f"Missing complete reports: {sorted(missing)}"
        )

    return reports


def validate_comparability(reports):
    signatures = []

    for report in reports.values():
        signature = sorted(
            (
                item["test_id"],
                item["category"],
                json.dumps(
                    item["expected"],
                    sort_keys=True
                )
            )
            for item in report["results"]
        )

        signatures.append(signature)

    if any(
        signature != signatures[0]
        for signature in signatures[1:]
    ):
        raise ValueError(
            "Reports contain different evaluation cases"
        )


def compare_models(reports):
    comparison = {}

    for model, report in reports.items():
        summary = report["summary"]

        attempted = summary["attempted_tests"]
        passed = summary["passed"]

        if attempted == 0:
            raise ValueError("Empty evaluation report")

        if summary["api_successes"] != attempted:
            raise ValueError("Incomplete API success")

        if summary["tests_with_token_usage"] != attempted:
            raise ValueError("Missing token usage")

        tokens = summary["reported_total_tokens"]

        comparison[model] = {
            "run_id": report["run_id"],
            "tests": attempted,
            "passed": passed,
            "failed": summary["failed"],
            "pass_rate": summary["pass_rate"],
            "average_latency_ms": (
                summary["average_latency_ms"]
            ),
            "total_tokens": tokens,
            "average_tokens_per_test": round(
                tokens / attempted, 2
            ),
            "categories": summary["categories"]
        }

    return comparison


def select_best(models, metric, highest=False):
    values = {
        name: data[metric]
        for name, data in models.items()
        if data[metric] is not None
    }

    if not values:
        return []

    best = (
        max(values.values())
        if highest
        else min(values.values())
    )

    return [
        name
        for name, value in values.items()
        if value == best
    ]


def main():
    reports = load_reports()

    validate_comparability(reports)

    models = compare_models(reports)

    winners = {
        "accuracy": select_best(
            models,
            "pass_rate",
            highest=True
        ),
        "latency": select_best(
            models,
            "average_latency_ms"
        ),
        "token_efficiency": select_best(
            models,
            "average_tokens_per_test"
        )
    }

    groq_tokens = models["groq-fast"]["total_tokens"]
    gemini_tokens = models["gemini-balanced"]["total_tokens"]

    token_reduction = (
        round(
            (groq_tokens - gemini_tokens)
            / groq_tokens * 100,
            2
        )
        if groq_tokens > 0
        else None
    )

    comparison = {
        "created_at": datetime.now(
            timezone.utc
        ).isoformat(),
        "models": models,
        "winners": winners,
        "gemini_token_reduction_percent": token_reduction,
        "limitations": [
            "Small controlled evaluation dataset",
            "Results apply only to tested tasks",
            "Provider token accounting may differ",
            "Not sufficient for automatic routing changes"
        ]
    }

    print("\nMODEL COMPARISON")
    print("=" * 60)

    for name, data in models.items():
        print(f"\nModel: {name}")
        print(
            f"Pass rate: {data['pass_rate']}%"
        )
        print(
            f"Average latency: "
            f"{data['average_latency_ms']} ms"
        )
        print(
            f"Total tokens: {data['total_tokens']}"
        )
        print(
            f"Average tokens per test: "
            f"{data['average_tokens_per_test']}"
        )

    print("\nCATEGORY WINNERS")

    for category, names in winners.items():
        print(f"{category}: {', '.join(names)}")

    print(
        "\nGemini token reduction:",
        token_reduction,
        "%"
    )

    with OUTPUT_PATH.open("w", encoding="utf-8") as file:
        json.dump(
            comparison,
            file,
            indent=2,
            ensure_ascii=False
        )

    print("\nComparison saved:", OUTPUT_PATH)


if __name__ == "__main__":
    main()
