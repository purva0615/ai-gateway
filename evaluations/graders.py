
import json


def strict_equal(actual, expected):
    """Compare JSON values without allowing type mismatches."""

    if type(actual) is not type(expected):
        return False

    if isinstance(expected, dict):
        if actual.keys() != expected.keys():
            return False

        return all(
            strict_equal(actual[key], expected[key])
            for key in expected
        )

    if isinstance(expected, list):
        if len(actual) != len(expected):
            return False

        return all(
            strict_equal(a, e)
            for a, e in zip(actual, expected)
        )

    return actual == expected


def grade_exact(actual, expected):
    """Grade exact text responses."""

    if not isinstance(actual, str):
        return False

    return actual.strip() == expected


def grade_json_exact(actual, expected):
    """Grade JSON structure, values and data types."""

    try:
        parsed = json.loads(actual)
    except (ValueError, TypeError):
        return False

    return strict_equal(parsed, expected)


GRADERS = {
    "exact": grade_exact,
    "json_exact": grade_json_exact
}


def evaluate_response(test_case, actual):
    """Select and execute the appropriate grader."""

    grader_name = test_case["grader"]
    expected = test_case["expected"]

    if grader_name not in GRADERS:
        raise ValueError(
            f"Unsupported grader: {grader_name}"
        )

    grader = GRADERS[grader_name]
    passed = grader(actual, expected)

    return {
        "test_id": test_case["id"],
        "category": test_case["category"],
        "grader": grader_name,
        "expected": expected,
        "actual": actual,
        "pass": passed
    }


def self_test():
    tests = [
        ("Exact correct", grade_exact("102", "102"), True),
        ("Exact incorrect", grade_exact("103", "102"), False),
        ("Whitespace", grade_exact(" 102 ", "102"), True),
        ("Case mismatch", grade_exact("yes", "YES"), False),
        ("Empty response", grade_exact("", "YES"), False),
        ("Null response", grade_exact(None, "YES"), False),

        (
            "Valid JSON",
            grade_json_exact(
                '{"status":"healthy","uptime":99}',
                {"status": "healthy", "uptime": 99}
            ),
            True
        ),
        (
            "Different key order",
            grade_json_exact(
                '{"uptime":99,"status":"healthy"}',
                {"status": "healthy", "uptime": 99}
            ),
            True
        ),
        (
            "Invalid JSON",
            grade_json_exact("invalid json", {}),
            False
        ),
        (
            "Wrong data type",
            grade_json_exact(
                '{"uptime":"99"}',
                {"uptime": 99}
            ),
            False
        ),
        (
            "Extra JSON field",
            grade_json_exact(
                '{"uptime":99,"extra":true}',
                {"uptime": 99}
            ),
            False
        ),
        (
            "Missing JSON field",
            grade_json_exact(
                '{"status":"healthy"}',
                {"status": "healthy", "uptime": 99}
            ),
            False
        ),
        (
            "Boolean versus integer",
            grade_json_exact(
                '{"value":true}',
                {"value": 1}
            ),
            False
        ),
        (
            "Nested JSON",
            grade_json_exact(
                '{"data":{"values":[1,2,3]}}',
                {"data": {"values": [1, 2, 3]}}
            ),
            True
        )
    ]

    passed = 0

    for name, actual, expected in tests:
        success = actual == expected

        if success:
            passed += 1

        status = "PASS" if success else "FAIL"
        print(f"[{status}] {name}")

    print(f"\nPassed: {passed}/{len(tests)}")
    print(f"Accuracy: {passed / len(tests) * 100:.2f}%")

    if passed != len(tests):
        raise SystemExit(1)


if __name__ == "__main__":
    self_test()
