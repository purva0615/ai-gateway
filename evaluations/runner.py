
import argparse
import hashlib
import json
import os
import time
import statistics
from pathlib import Path
from datetime import datetime, timezone
from uuid import uuid4

import httpx

from graders import GRADERS, evaluate_response
from tool_grader import grade_tool_call


BASE_DIR = Path(__file__).resolve().parent
DATASET_PATH = BASE_DIR / "dataset.json"
REPORT_DIR = BASE_DIR / "reports"


def load_dataset(path=DATASET_PATH):
    with path.open("r", encoding="utf-8") as file:
        dataset = json.load(file)

    if not isinstance(dataset, list) or not dataset:
        raise ValueError("Dataset must be a non-empty list")

    required = {
        "id",
        "category",
        "prompt",
        "expected",
        "grader",
        "max_tokens"
    }

    seen = set()

    for case in dataset:
        if not isinstance(case, dict):
            raise ValueError("Invalid test case")

        if not required.issubset(case):
            raise ValueError("Missing required test fields")

        if case["id"] in seen:
            raise ValueError("Duplicate test ID")

        if case["grader"] not in {*GRADERS, "tool_call"}:
            raise ValueError("Unsupported grader")

        if type(case["max_tokens"]) is not int:
            raise ValueError("Invalid token budget")

        if not 1 <= case["max_tokens"] <= 4096:
            raise ValueError("Invalid token budget")

        if case["grader"] == "tool_call":
            tools = case.get("tools")
            expected = case["expected"]
            if not isinstance(tools, list) or not tools:
                raise ValueError("Tool case requires tools")
            if (not isinstance(expected, dict)
                or not isinstance(expected.get("name"), str)
                or not isinstance(expected.get("arguments"), dict)):
                raise ValueError("Invalid expected tool call")
            if not any(
                isinstance(t, dict) and t.get("type") == "function"
                and isinstance(t.get("function"), dict)
                and t["function"].get("name") == expected["name"]
                for t in tools
            ):
                raise ValueError("Expected function not declared")

        seen.add(case["id"])

    return dataset


def build_payload(model, case):
    payload = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": case["prompt"]
            }
        ],
        "temperature": 0,
        "max_tokens": case["max_tokens"]
    }

    if "response_format" in case:
        payload["response_format"] = case["response_format"]

    if "tools" in case:
        payload["tools"] = case["tools"]

    return payload


def run_case(client, url, model, case):
    payload = build_payload(model, case)

    result = {
        "model": model,
        "test_id": case["id"],
        "category": case["category"],
        "grader": case["grader"],
        "expected": case["expected"],
        "actual": None,
        "pass": False,
        "status": None,
        "usage": None
    }

    start = time.perf_counter()

    try:
        response = client.post(url, json=payload)

        result["status"] = response.status_code
        result["latency_ms"] = round(
            (time.perf_counter() - start) * 1000,
            2
        )

        if response.status_code != 200:
            result["error"] = response.text[:500]
            return result

        data = response.json()

        if data.get("demo"):
            result["error"] = "Unexpected demo response"
            return result

        choice = data["choices"][0]
        message = choice["message"]
        if not isinstance(message, dict):
            raise ValueError("Invalid assistant message")

        if case["grader"] == "tool_call":
            # Grade the full message, but persist only proposed calls.
            # Never execute tools during evaluation.
            result["actual"] = message.get("tool_calls")
            result["pass"] = grade_tool_call(message, case["expected"])
            expected_finish = "tool_calls"
        else:
            result.update(evaluate_response(case, message.get("content")))
            expected_finish = "stop"
            if message.get("tool_calls"):
                result["pass"] = False

        result["usage"] = data.get("usage")
        result["finish_reason"] = choice.get("finish_reason")

        if result["finish_reason"] != expected_finish:
            result["pass"] = False
            result["error"] = "Unexpected finish reason"

        result["request_id"] = data.get(
            "gateway", {}
        ).get("request_id")

        return result

    except httpx.HTTPError as error:
        result["error"] = type(error).__name__

    except (ValueError, KeyError, IndexError, TypeError) as error:
        result["error"] = type(error).__name__

    result["latency_ms"] = round(
        (time.perf_counter() - start) * 1000,
        2
    )

    return result


def summarise(results):
    total = len(results)

    passed = sum(
        item["pass"] for item in results
    )

    latencies = [
        item["latency_ms"]
        for item in results
        if item.get("status") == 200
    ]

    token_values = [
        item["usage"]["total_tokens"]
        for item in results
        if isinstance(item.get("usage"), dict)
        and type(
            item["usage"].get("total_tokens")
        ) is int
    ]

    categories = {}

    for item in results:
        category = item["category"]

        group = categories.setdefault(
            category,
            {"passed": 0, "total": 0}
        )

        group["total"] += 1
        group["passed"] += int(item["pass"])

    return {
        "attempted_tests": total,
        "passed": passed,
        "failed": total - passed,
        "pass_rate": round(
            passed / total * 100, 2
        ) if total else None,
        "api_successes": sum(
            item.get("status") == 200
            for item in results
        ),
        "average_latency_ms": round(
            statistics.mean(latencies), 2
        ) if latencies else None,
        "reported_total_tokens": sum(token_values),
        "tests_with_token_usage": len(token_values),
        "categories": categories
    }


def dataset_fingerprint(cases):
    canonical = json.dumps(cases, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def save_report(model, results, planned, stopped, dataset_path, cases):
    report_dir = REPORT_DIR if dataset_path.name == "dataset.json" else BASE_DIR / "tool_reports"
    report_dir.mkdir(
        parents=True,
        exist_ok=True
    )

    timestamp = datetime.now(timezone.utc)

    report = {
        "run_id": uuid4().hex,
        "model": model,
        "created_at": timestamp.isoformat(),
        "dataset": dataset_path.name,
        "dataset_sha256": dataset_fingerprint(cases),
        "temperature": 0,
        "planned_tests": planned,
        "skipped_tests": planned - len(results),
        "stopped_early": stopped,
        "summary": summarise(results),
        "results": results
    }

    filename = (
        timestamp.strftime("%Y%m%d_%H%M%S")
        + "_"
        + report["run_id"][:8]
        + ".json"
    )

    path = report_dir / filename

    with path.open("w", encoding="utf-8") as file:
        json.dump(
            report,
            file,
            indent=2,
            ensure_ascii=False
        )

    print("\nEvaluation summary:")
    print(json.dumps(report["summary"], indent=2))
    print("\nReport saved:", path)


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--models",
        nargs="+",
        required=True,
        choices=["groq-fast", "gemini-balanced"]
    )

    parser.add_argument(
        "--dry-run",
        action="store_true"
    )

    parser.add_argument(
        "--confirm-free",
        action="store_true"
    )

    parser.add_argument(
        "--limit",
        type=int,
        default=5
    )

    parser.add_argument(
        "--dataset", choices=["dataset.json", "tool_dataset.json"],
        default="dataset.json"
    )

    args = parser.parse_args()

    if not 1 <= args.limit <= 5:
        parser.error("Limit must be between 1 and 5")

    dataset_path = BASE_DIR / args.dataset
    dataset = load_dataset(dataset_path)[:args.limit]
    print("Dataset:", dataset_path.name)
    print("Dataset SHA-256:", dataset_fingerprint(dataset))

    print("Dataset loaded successfully")
    print("Selected test cases:", len(dataset))
    print("Selected models:", ", ".join(args.models))

    if args.dry_run:
        for model in args.models:
            for case in dataset:
                build_payload(model, case)

                print(
                    f"[READY] {model} | "
                    f"{case['id']} | "
                    f"max_tokens={case['max_tokens']}"
                )

        print(
            "\nPlanned API requests:",
            len(dataset) * len(args.models)
        )
        print("Actual API requests: 0")
        print("Dry run completed successfully.")
        return

    if not args.confirm_free:
        parser.error(
            "Confirm provider billing is disabled "
            "using --confirm-free"
        )

    key = os.getenv("GATEWAY_KEY")

    if not key:
        parser.error("GATEWAY_KEY is not set")

    url = "http://127.0.0.1:8000/v1/chat/completions"

    headers = {
        "Authorization": "Bearer " + key
    }

    with httpx.Client(
        headers=headers,
        timeout=60,
        follow_redirects=False
    ) as client:

        for model in args.models:
            results = []
            stopped = False

            print("\nEvaluating:", model)

            for index, case in enumerate(dataset):
                if model == "gemini-balanced" and index > 0:
                    print("Rate-limit pacing: 22 seconds")
                    time.sleep(22)

                result = run_case(
                    client,
                    url,
                    model,
                    case
                )

                results.append(result)
                status = (
                    "PASS" if result["pass"]
                    else "FAIL"
                )

                print(
                    f"[{status}] {case['id']} | "
                    f"HTTP {result['status']} | "
                    f"{result['latency_ms']} ms"
                )

                if result.get("status") in (
                    401, 403, 429, 503
                ) or result.get("status") is None:

                    print(
                        "Stopping to protect quota "
                        "or investigate API failure."
                    )
                    stopped = True
                    break

            save_report(
                model,
                results,
                len(dataset),
                stopped,
                dataset_path,
                dataset
            )

            if stopped:
                break


if __name__ == "__main__":
    main()
