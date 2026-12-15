
import json
from graders import strict_equal


def grade_tool_call(message, expected):
    """Validate an LLM-generated function call."""

    if not isinstance(message, dict):
        return False

    calls = message.get("tool_calls")

    if not isinstance(calls, list):
        return False

    if len(calls) != 1:
        return False

    call = calls[0]

    if not isinstance(call, dict):
        return False

    if call.get("type") != "function":
        return False

    call_id = call.get("id")

    if not isinstance(call_id, str) or not call_id.strip():
        return False

    function = call.get("function")

    if not isinstance(function, dict):
        return False

    if function.get("name") != expected["name"]:
        return False

    raw_arguments = function.get("arguments")

    if not isinstance(raw_arguments, str):
        return False

    try:
        arguments = json.loads(raw_arguments)
    except (ValueError, TypeError):
        return False

    if not isinstance(arguments, dict):
        return False

    return strict_equal(
        arguments,
        expected["arguments"]
    )


def make_message(
    name="calculate_savings",
    arguments=None
):
    if arguments is None:
        arguments = {
            "income": 50000,
            "expenses": 30000
        }

    return {
        "role": "assistant",
        "tool_calls": [
            {
                "id": "test_call_001",
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": json.dumps(arguments)
                }
            }
        ]
    }


def self_test():
    expected = {
        "name": "calculate_savings",
        "arguments": {
            "income": 50000,
            "expenses": 30000
        }
    }

    invalid_json = make_message()

    invalid_json["tool_calls"][0]["function"][
        "arguments"
    ] = "invalid json"

    multiple_calls = make_message()

    multiple_calls["tool_calls"].append(
        multiple_calls["tool_calls"][0].copy()
    )

    missing_id = make_message()
    del missing_id["tool_calls"][0]["id"]

    wrong_type = make_message()
    wrong_type["tool_calls"][0]["type"] = "unknown"

    tests = [
        (
            "Correct tool and arguments",
            make_message(),
            True
        ),
        (
            "Wrong tool name",
            make_message(name="delete_account"),
            False
        ),
        (
            "Wrong argument value",
            make_message(arguments={
                "income": 50000,
                "expenses": 20000
            }),
            False
        ),
        (
            "Missing argument",
            make_message(arguments={
                "income": 50000
            }),
            False
        ),
        (
            "Unexpected argument",
            make_message(arguments={
                "income": 50000,
                "expenses": 30000,
                "admin": True
            }),
            False
        ),
        (
            "Wrong argument data type",
            make_message(arguments={
                "income": "50000",
                "expenses": 30000
            }),
            False
        ),
        (
            "Different argument order",
            make_message(arguments={
                "expenses": 30000,
                "income": 50000
            }),
            True
        ),
        (
            "Invalid argument JSON",
            invalid_json,
            False
        ),
        (
            "Multiple tool calls",
            multiple_calls,
            False
        ),
        (
            "No tool calls",
            {"role": "assistant"},
            False
        ),
        (
            "Empty tool calls",
            {"tool_calls": []},
            False
        ),
        (
            "Null assistant message",
            None,
            False
        ),
        (
            "Missing tool call ID",
            missing_id,
            False
        ),
        (
            "Invalid tool type",
            wrong_type,
            False
        )
    ]

    passed = 0

    for name, message, expected_grade in tests:
        actual_grade = grade_tool_call(
            message,
            expected
        )

        success = actual_grade == expected_grade

        if success:
            passed += 1

        status = "PASS" if success else "FAIL"

        print(f"[{status}] {name}")

    print(f"\nPassed: {passed}/{len(tests)}")
    print(
        f"Accuracy: "
        f"{passed / len(tests) * 100:.2f}%"
    )

    if passed != len(tests):
        raise SystemExit(1)


if __name__ == "__main__":
    self_test()
