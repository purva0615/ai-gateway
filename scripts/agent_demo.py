
import os
import json
import math
import httpx

URL = "http://127.0.0.1:8000/v1/chat/completions"

HEADERS = {
    "Authorization": "Bearer " + os.environ["GATEWAY_KEY"],
    "Content-Type": "application/json"
}

MODEL = "gemini-balanced"


# Deterministic financial calculation
def calculate_savings(income, expenses):
    if type(income) not in (int, float):
        raise ValueError("Invalid income")

    if type(expenses) not in (int, float):
        raise ValueError("Invalid expenses")

    if not math.isfinite(income) or not math.isfinite(expenses):
        raise ValueError("Non-finite financial value")

    if income < 0 or expenses < 0:
        raise ValueError("Values cannot be negative")

    return {
        "monthly_savings": income - expenses,
        "currency": "INR"
    }


# Available tools
tools = [
    {
        "type": "function",
        "function": {
            "name": "calculate_savings",
            "description": "Calculate monthly savings",
            "parameters": {
                "type": "object",
                "properties": {
                    "income": {"type": "number"},
                    "expenses": {"type": "number"}
                },
                "required": ["income", "expenses"]
            }
        }
    }
]


# Initial conversation
messages = [
    {
        "role": "user",
        "content": (
            "My monthly income is INR 50000 "
            "and expenses are INR 30000. "
            "Use the calculate_savings tool "
            "and explain the result briefly."
        )
    }
]


# Send request to AI Gateway
def call_model(messages):
    response = httpx.post(
        URL,
        headers=HEADERS,
        json={
            "model": MODEL,
            "messages": messages,
            "tools": tools,
            "temperature": 0,
            "max_tokens": 256
        },
        timeout=60
    )

    if response.status_code >= 400:
        print("\nHTTP status:", response.status_code)
        print("Error response:", response.text)

    response.raise_for_status()
    return response.json()


# Stage 1: Ask the model to select a tool
first = call_model(messages)

assistant_message = first["choices"][0]["message"]
tool_calls = assistant_message.get("tool_calls", [])

if not tool_calls:
    raise RuntimeError("Model did not select a tool")

if len(tool_calls) != 1:
    raise RuntimeError("Expected exactly one tool call")

messages.append(assistant_message)


# Stage 2: Validate and execute the selected tool
for call in tool_calls:
    name = call["function"]["name"]
    arguments = json.loads(call["function"]["arguments"])

    print("\nSelected tool:", name)
    print("Arguments:", arguments)

    if name != "calculate_savings":
        raise ValueError("Unauthorised tool")

    if not isinstance(arguments, dict):
        raise ValueError("Invalid argument structure")

    if set(arguments) != {"income", "expenses"}:
        raise ValueError("Unexpected tool arguments")

    result = calculate_savings(**arguments)

    print("Python calculation result:", result)

    messages.append({
        "role": "tool",
        "tool_call_id": call["id"],
        "content": json.dumps(result)
    })


# Stage 3: Return the tool result to the model
second = call_model(messages)

choice = second["choices"][0]

if choice["message"].get("tool_calls"):
    raise RuntimeError("Unexpected additional tool call")

if choice.get("finish_reason") != "stop":
    raise RuntimeError("Model response did not complete normally")

print("\nFinal AI response:")
print(choice["message"].get("content"))

print("\nFirst request usage:", first.get("usage"))
print("Second request usage:", second.get("usage"))

print("\nAgent execution completed successfully.")
