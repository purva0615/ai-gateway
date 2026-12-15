
import json
import math
from pathlib import Path
from datetime import datetime, timezone


BASE_DIR = Path(__file__).resolve().parent
INPUT_PATH = BASE_DIR / "comparison.json"
OUTPUT_PATH = BASE_DIR / "routing_advice.json"

import sys
sys.path.insert(0, str(BASE_DIR.parent))
from gateway.routing_advisor import WEIGHTS, MIN_TESTS, positive_number, score_models

def main():
    with INPUT_PATH.open(
        "r", encoding="utf-8"
    ) as file:
        comparison = json.load(file)

    ranking = score_models(
        comparison["models"]
    )

    highest_score = ranking[0]["score"]

    recommended = [
        item["model"]
        for item in ranking
        if item["score"] == highest_score
    ]

    advice = {
        "created_at": datetime.now(
            timezone.utc
        ).isoformat(),

        "mode": "advisory",
        "dataset": "general_evaluation",
        "weights": WEIGHTS,
        "ranking": ranking,
        "recommended_models": recommended,

        "automatic_routing_enabled": False,

        "limitations": [
            "Small controlled evaluation dataset",
            "Recommendations apply to tested tasks",
            "Tool evaluations are excluded",
            "Provider token accounting may differ",
            "API reliability uses successful runs only",
            "Provider health and quotas require runtime checks",
            "Manual routing policies remain authoritative"
        ]
    }

    print("\nEVALUATION-BASED MODEL SCORING")
    print("=" * 50)

    for index, item in enumerate(ranking, 1):

        print(
            f"\nRank {index}: {item['model']}"
        )

        print(f"Score: {item['score']}/100")

        for key, value in item["components"].items():
            print(f"  {key}: {value}")

        print("Tests:", item["tests"])
        print("Evidence:", item["evidence"])

    print(
        "\nRecommended:",
        ", ".join(recommended)
    )

    print("Mode: advisory")
    print("Automatic routing: DISABLED")

    with OUTPUT_PATH.open(
        "w", encoding="utf-8"
    ) as file:
        json.dump(
            advice,
            file,
            indent=2
        )

    print("\nAdvice saved:", OUTPUT_PATH)


if __name__ == "__main__":
    main()
