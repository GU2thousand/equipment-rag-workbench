"""Create blind ballots, reconcile independent labels and record disputed decisions."""

import argparse
import json
import secrets
from collections import Counter
from pathlib import Path

from .civic_scoring import case_digest, validate_label

LABEL_FIELDS = {
    "expected_behavior",
    "reason_code",
    "allowed_sources",
    "forbidden_sources",
    "gold_answer_points",
    "required_evidence_groups",
    "critical_errors",
}


def _write(path: Path, data: dict) -> None:
    with path.open("x", encoding="utf-8") as file:
        json.dump(data, file, indent=2, ensure_ascii=False)
        file.write("\n")


def _read(path: Path) -> dict | list:
    return json.loads(path.read_text(encoding="utf-8"))


def _form(items: list[dict]) -> dict:
    return {
        "reviewer_id": None,
        "source": None,
        "items": [dict(item, label=None, notes="") for item in items],
    }


def prepare(cases: list[dict], directory: Path) -> None:
    questions = {}
    for case in cases:
        key, question = case["case_id"], case["question"]
        if not key.strip() or key in questions or not question.strip():
            raise ValueError("duplicate or empty case ID or question")
        questions[key] = question
    if not questions:
        raise ValueError("no questions")
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    manifest = {"case_hashes": {case["case_id"]: case_digest(case) for case in cases}}
    for name in ("first", "second"):
        mapping = {secrets.token_hex(12): key for key in questions}
        prompts = [{"item_id": item, "question": questions[key]} for item, key in mapping.items()]
        secrets.SystemRandom().shuffle(prompts)
        _write(directory / f"{name}.json", _form(prompts))
        manifest[name] = mapping
    _write(directory / "manifest.json", {"questions": questions, **manifest})


def _ballot(form: dict, expected: dict[str, dict], *, deciding: bool = False) -> tuple[dict, dict]:
    reviewer_id = (form["reviewer_id"] or "").strip().casefold()
    if not reviewer_id or form["source"] not in ("human_declared", "ai_assisted"):
        raise ValueError("reviewer_id and declared source required")
    votes = {}
    for item in form["items"]:
        key = item["item_id"]
        prompt = {k: v for k, v in item.items() if k not in ("label", "notes")}
        if key in votes or expected.get(key) != prompt:
            raise ValueError("duplicate, stale or modified ballot item")
        label = item["label"]
        if not isinstance(item["notes"], str):
            raise TypeError("notes must be text")
        if label is not None:
            if set(label) != LABEL_FIELDS:
                raise ValueError("invalid label fields")
            validate_label(label)
            if not isinstance(label["critical_errors"], list) or any(
                not isinstance(error, str) or not error.strip() for error in label["critical_errors"]
            ):
                raise ValueError("invalid critical errors")
            if deciding and not item["notes"].strip():
                raise ValueError("adjudication requires a written rationale")
        votes[key] = {"label": label, "notes": item["notes"]}
    if votes.keys() != expected.keys():
        raise ValueError("missing ballot items, leave label null for unfinished work")
    return {"reviewer_id": reviewer_id, "source": form["source"]}, votes


def _unordered(label: dict) -> dict:
    result = dict(label)
    for field in ("gold_answer_points", "critical_errors", "allowed_sources", "forbidden_sources"):
        result[field] = sorted(label[field])
    result["required_evidence_groups"] = sorted(
        sorted(json.dumps(ref, sort_keys=True) for ref in group["any_of"])
        for group in label["required_evidence_groups"]
    )
    return result


def reconcile(directory: Path, adjudication: Path | None = None) -> dict:
    manifest = _read(directory / "manifest.json")
    questions = manifest["questions"]
    reviewers, ballots = [], []
    for name in ("first", "second"):
        mapping = manifest[name]
        if len(mapping) != len(questions) or set(mapping.values()) != questions.keys():
            raise ValueError("manifest does not cover all questions")
        prompts = {token: {"item_id": token, "question": questions[key]} for token, key in mapping.items()}
        reviewer, votes = _ballot(_read(directory / f"{name}.json"), prompts)
        reviewers.append(reviewer)
        ballots.append({mapping[token]: vote for token, vote in votes.items()})

    first_ids = {key: token for token, key in manifest["first"].items()}
    records, disputes = {}, {}
    for key, question in questions.items():
        left, right = (ballot[key] for ballot in ballots)
        a, b = left["label"], right["label"]
        record = {
            "case_id": key,
            "case_hash": manifest["case_hashes"][key],
            "votes": [left, right],
            "label": None,
            "state": "pending",
        }
        if a is not None and b is not None:
            if _unordered(a) == _unordered(b):
                record.update(state="agreement", label=a)
            else:
                token = first_ids[key]
                disputes[token] = {"item_id": token, "question": question, "alternatives": [a, b]}
                record["state"] = "disagreement"
        records[key] = record

    form = _read(adjudication) if adjudication else _form(list(disputes.values()))
    if adjudication:
        reviewer, decisions = _ballot(form, disputes, deciding=True)
        reviewers.append(reviewer)
        for token, decision in decisions.items():
            if decision["label"] is not None:
                records[manifest["first"][token]].update(
                    state="adjudicated", label=decision["label"], rationale=decision["notes"]
                )
    if len({person["reviewer_id"] for person in reviewers}) != len(reviewers):
        raise ValueError("reviewers and adjudicator must be distinct")
    counts = Counter(r["state"] for r in records.values())
    return {
        "identity_verified": False,
        "reviewers": reviewers,
        "total": len(records),
        "counts": dict(counts),
        "records": list(records.values()),
        "adjudication": form,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Independent CivicKB annotation packets")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("prepare", help="write two question-only ballots and a private key")
    create.add_argument("--cases", type=Path, required=True)
    create.add_argument("--directory", type=Path, required=True)
    merge = commands.add_parser("reconcile", help="check both ballots and any third-party decisions")
    merge.add_argument("--directory", type=Path, required=True)
    arbitration = merge.add_mutually_exclusive_group()
    arbitration.add_argument("--adjudication", type=Path)
    arbitration.add_argument("--ballot", type=Path, help="write a separate blind decision form")
    merge.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            prepare(_read(args.cases), args.directory)
        else:
            report = reconcile(args.directory, args.adjudication)
            if args.ballot:
                _write(args.ballot, report["adjudication"])
            _write(args.out, report)
    except (OSError, KeyError, ValueError, TypeError, AttributeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
