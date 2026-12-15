
from copy import deepcopy
from scoring import score_models


BASE_MODELS = {
    "groq-fast": {
        "run_id": "groq-test",
        "tests": 5,
        "pass_rate": 100.0,
        "average_latency_ms": 3046.47,
        "average_tokens_per_test": 148.6
    },
    "gemini-balanced": {
        "run_id": "gemini-test",
        "tests": 5,
        "pass_rate": 100.0,
        "average_latency_ms": 3133.41,
        "average_tokens_per_test": 24.8
    }
}


def test_expected_ranking():
    results = score_models(deepcopy(BASE_MODELS))

    assert results[0]["model"] == "gemini-balanced"
    assert results[0]["score"] == 99.45
    assert results[1]["score"] == 75.01


def test_score_range():
    results = score_models(deepcopy(BASE_MODELS))

    assert all(
        0 <= item["score"] <= 100
        for item in results
    )


def test_identical_models():
    models = deepcopy(BASE_MODELS)

    models["gemini-balanced"] = deepcopy(
        models["groq-fast"]
    )

    results = score_models(models)

    assert results[0]["score"] == 100
    assert results[1]["score"] == 100


def test_limited_evidence():
    results = score_models(deepcopy(BASE_MODELS))

    assert all(
        item["evidence"] == "limited"
        for item in results
    )


def test_expanded_evidence():
    models = deepcopy(BASE_MODELS)

    for model in models.values():
        model["tests"] = 30

    results = score_models(models)

    assert all(
        item["evidence"] == "expanded"
        for item in results
    )


def expect_rejection(models):
    try:
        score_models(models)
    except ValueError:
        return

    raise AssertionError("Invalid input was accepted")


def test_zero_latency():
    models = deepcopy(BASE_MODELS)
    models["groq-fast"]["average_latency_ms"] = 0
    expect_rejection(models)


def test_negative_tokens():
    models = deepcopy(BASE_MODELS)
    models["groq-fast"]["average_tokens_per_test"] = -1
    expect_rejection(models)


def test_invalid_accuracy():
    models = deepcopy(BASE_MODELS)
    models["groq-fast"]["pass_rate"] = 101
    expect_rejection(models)


def test_empty_evaluation():
    models = deepcopy(BASE_MODELS)
    models["groq-fast"]["tests"] = 0
    expect_rejection(models)


def test_single_model():
    models = {
        "groq-fast": deepcopy(
            BASE_MODELS["groq-fast"]
        )
    }

    expect_rejection(models)


def test_infinite_latency():
    models = deepcopy(BASE_MODELS)
    models["groq-fast"]["average_latency_ms"] = float("inf")
    expect_rejection(models)


def test_nan_token_usage():
    models = deepcopy(BASE_MODELS)
    models["groq-fast"]["average_tokens_per_test"] = float("nan")
    expect_rejection(models)


if __name__ == "__main__":
    tests = [
        test_expected_ranking,
        test_score_range,
        test_identical_models,
        test_limited_evidence,
        test_expanded_evidence,
        test_zero_latency,
        test_negative_tokens,
        test_invalid_accuracy,
        test_empty_evaluation,
        test_single_model,
        test_infinite_latency,
        test_nan_token_usage
    ]

    passed = 0

    for test in tests:
        try:
            test()
            print(f"[PASS] {test.__name__}")
            passed += 1

        except Exception as error:
            print(f"[FAIL] {test.__name__}: {error}")

    print(f"\nPassed: {passed}/{len(tests)}")

    if passed != len(tests):
        raise SystemExit(1)
