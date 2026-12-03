"""Export the shared intent examples as Rasa 3.x training data."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "rag_mvp" / "intents.json"
OUTPUT = ROOT / "rasa_nlu" / "generated" / "nlu.yml"


def export_examples(examples):
    blocks = ["version: '3.1'\n\nnlu:"]
    for intent, phrases in examples.items():
        lines = [f"  - intent: {intent}", "    examples: |"]
        lines.extend(f"      - {phrase}" for phrase in phrases)
        blocks.append("\n".join(lines))
    return "\n".join(blocks) + "\n"


def main():
    examples = json.loads(EXAMPLES.read_text(encoding="utf-8"))
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(export_examples(examples), encoding="utf-8")
    print(OUTPUT.relative_to(ROOT))


if __name__ == "__main__":
    main()
