"""Export only question inputs for the smoke run."""

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QUESTION_DIR = ROOT.parent / "01-项目任务书/验收题集"
DEVELOPMENT = QUESTION_DIR / "开发题-140题-含参考答案与证据.jsonl"
INPUT_FIELDS = ("case_id", "question", "conversation_history")


def read_jsonl(path):
    with path.open(encoding="utf-8") as source:
        return [json.loads(line) for line in source]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEVELOPMENT)
    parser.add_argument("--output", type=Path, default=ROOT / "runs/inputs/smoke-20.jsonl")
    args = parser.parse_args()
    inputs = [
        {key: row[key] for key in INPUT_FIELDS}
        for row in read_jsonl(args.source)
        if row["smoke"] is True
    ]
    if args.source == DEVELOPMENT and len(inputs) != 20:
        parser.error(f"expected 20 smoke inputs, found {len(inputs)}")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n"
                                   for row in inputs), encoding="utf-8")
    print(f"Exported {len(inputs)} smoke inputs")


if __name__ == "__main__":
    main()
