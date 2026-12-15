import json
import math
from datetime import datetime, timezone

WEIGHTS = {
    "accuracy": 0.40,
    "token_efficiency": 0.30,
    "latency": 0.20,
    "reliability": 0.10
}

MIN_TESTS = 30


def positive_number(value):
    return (
        type(value) in (int, float)
        and math.isfinite(value)
        and value > 0
    )


def score_models(models):
    if len(models) < 2:
        raise ValueError(
            "At least two comparable models required"
        )

    if not math.isclose(sum(WEIGHTS.values()), 1.0):
        raise ValueError("Invalid scoring weights")

    for name, model in models.items():
        if not positive_number(
            model["average_latency_ms"]
        ):
            raise ValueError(
                f"Invalid latency for {name}"
            )

        if not positive_number(
            model["average_tokens_per_test"]
        ):
            raise ValueError(
                f"Invalid token usage for {name}"
            )

        if not 0 <= model["pass_rate"] <= 100:
            raise ValueError(
                f"Invalid accuracy for {name}"
            )

        if (
            type(model["tests"]) is not int
            or model["tests"] <= 0
        ):
            raise ValueError("Invalid test count")

    best_latency = min(
        m["average_latency_ms"]
        for m in models.values()
    )

    best_tokens = min(
        m["average_tokens_per_test"]
        for m in models.values()
    )

    results = []

    for name, model in models.items():

        components = {
            "accuracy": model["pass_rate"],

            "token_efficiency": (
                best_tokens
                / model["average_tokens_per_test"]
                * 100
            ),

            "latency": (
                best_latency
                / model["average_latency_ms"]
                * 100
            ),

            # compare.py currently accepts only reports
            # where every API request returned HTTP 200.
            "reliability": 100.0
        }

        score = sum(
            components[key] * WEIGHTS[key]
            for key in WEIGHTS
        )

        results.append({
            "model": name,
            "run_id": model["run_id"],
            "score": round(score, 2),
            "components": {
                key: round(value, 2)
                for key, value in components.items()
            },
            "tests": model["tests"],
            "evidence": (
                "limited"
                if model["tests"] < MIN_TESTS
                else "expanded"
            )
        })

    return sorted(
        results,
        key=lambda item: item["score"],
        reverse=True
    )


LIMITATIONS = [
    "Experimental weights; scores are not accuracy percentages.",
    "Only complete general evaluations with successful API responses are compared; reliability is selection-biased.",
    "Tool evaluations are excluded; provider token accounting may differ.",
    "Historical aliases do not establish the underlying model version.",
    "Current health, quotas and application eligibility are not assessed.",
    "Manual routing policies remain authoritative."
]


def build_advice(rows, allowed_models):
    """Read-only advisory ranking from recent imported reports."""
    advice = {
        "mode": "advisory", "automatic_routing_enabled": False,
        "dataset": "general_evaluation", "weights": WEIGHTS,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "ranking": [], "recommended_models": [],
        "limitations": list(LIMITATIONS), "status": "insufficient_evidence"
    }
    groups = {}
    for row in rows:
        try:
            if row["model"] not in allowed_models:
                continue
            wrapper = json.loads(row["result"])
            if wrapper.get("type") != "live_evaluation":
                continue
            report = wrapper["report"]
            if (report["dataset"] != "dataset.json" or
                report["model"] != row["model"] or
                report["run_id"] != row["id"] or
                report["stopped_early"] or report["skipped_tests"] != 0):
                continue
            tests = report["results"]
            n = len(tests)
            if not n or report["planned_tests"] != n:
                continue
            if any(t["status"] != 200 or t["finish_reason"] != "stop" or
                   t["model"] != row["model"] or type(t["pass"]) is not bool or
                   t["grader"] not in ("exact", "json_exact") or
                   not positive_number(t["latency_ms"]) or
                   type(t["usage"]["total_tokens"]) is not int or
                   t["usage"]["total_tokens"] <= 0 for t in tests):
                continue
            if len({t["test_id"] for t in tests}) != n:
                continue
            fingerprint = report.get("dataset_sha256")
            if fingerprint is not None and (not isinstance(fingerprint, str) or len(fingerprint) != 64 or any(c not in "0123456789abcdef" for c in fingerprint)):
                continue
            signature = json.dumps(sorted((t["test_id"], t["category"], t["grader"], json.dumps(t["expected"], sort_keys=True)) for t in tests))
            group = groups.setdefault((fingerprint, signature), {})
            created = datetime.fromisoformat(row["created"])
            if created.tzinfo is None:
                continue
            metrics = {"run_id": row["id"], "tests": n,
                       "pass_rate": 100 * sum(t["pass"] for t in tests) / n,
                       "average_latency_ms": round(sum(t["latency_ms"] for t in tests) / n, 2),
                       "average_tokens_per_test": round(sum(t["usage"]["total_tokens"] for t in tests) / n, 2)}
            old = group.get(row["model"])
            if old is None or created > old[0]:
                group[row["model"]] = (created, metrics)
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            continue
    eligible = [(key, group) for key, group in groups.items() if len(group) >= 2]
    if not eligible:
        advice["limitations"].append("No matching complete reports for at least two configured live models.")
        return advice
    key, group = max(eligible, key=lambda pair: min(v[0] for v in pair[1].values()))
    ranking = score_models({name: item[1] for name, item in group.items()})
    for item in ranking:
        item["evaluated_at"] = group[item["model"]][0].isoformat()
    advice.update(status="ready", ranking=ranking,
                  dataset_sha256=key[0],
                  recommended_models=[r["model"] for r in ranking if r["score"] == ranking[0]["score"]])
    if key[0] is None:
        advice["limitations"].append("Legacy reports match test IDs, categories, graders and expected answers; prompt and token-budget equivalence cannot be verified by hash.")
    if any(r["evidence"] == "limited" for r in ranking):
        advice["limitations"].append("Fewer than 30 cases per model: limited evidence; do not automate routing.")
    return advice
