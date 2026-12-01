import json
import subprocess
import sys
from pathlib import Path


def test_export_contains_only_question_inputs(tmp_path):
    source = tmp_path / "development.jsonl"
    output = tmp_path / "smoke.jsonl"
    rows = [
        {
            "case_id": f"Q{number:03}",
            "question": f"Question {number}?",
            "conversation_history": [],
            "smoke": number != 2,
            "gold_answer_points": [{"text": "Answer for scoring only"}],
            "gold_evidence": [{"document_id": "D01"}],
        }
        for number in (1, 2, 3)
    ]
    source.write_text("".join(json.dumps(row) + "\n" for row in rows))
    tool = Path(__file__).resolve().parents[2] / "tools" / "export_smoke.py"
    subprocess.run([sys.executable, str(tool), "--source", str(source), "--output", str(output)],
                   check=True, capture_output=True, text=True)
    expected = [
        {key: row[key] for key in ("case_id", "question", "conversation_history")}
        for row in (rows[0], rows[2])
    ]
    assert [json.loads(line) for line in output.read_text().splitlines()] == expected
