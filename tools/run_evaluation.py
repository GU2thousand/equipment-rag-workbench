"""Run and review course evaluation locally."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from evaluation.reporting import write_report
from evaluation.runtime import compare, comparison_export, dump, execute_run, load, review_template


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    run.add_argument("--cases", type=Path, required=True)
    run.add_argument("--label", required=True)
    run.add_argument("--api", default="http://127.0.0.1:8000",
                     choices=["http://127.0.0.1:8000"])
    run.add_argument("--smoke-only", action="store_true")
    run.add_argument("--fake-server", action="store_true")
    run.add_argument("--resume", action="store_true")
    run.add_argument("--config", type=Path)
    template = commands.add_parser("review-template")
    template.add_argument("directory", type=Path)
    template.add_argument("--structural", action="store_true")
    report = commands.add_parser("report")
    report.add_argument("directory", type=Path)
    compare_parser = commands.add_parser("compare")
    compare_parser.add_argument("left", type=Path, nargs="?")
    compare_parser.add_argument("right", type=Path, nargs="?")
    compare_parser.add_argument("--a", type=Path)
    compare_parser.add_argument("--b", type=Path)
    compare_parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.command == "run":
        directory = execute_run(args.cases, args.label, args.api, smoke_only=args.smoke_only,
                                fake=args.fake_server, resume=args.resume, config_path=args.config)
        review_path = directory / "reviews.json"
        previous = {row["case_id"]: row for row in load(review_path)} if review_path.exists() else {}
        fresh = review_template(directory, structural=not args.fake_server)
        dump(review_path, [previous[row["case_id"]] if previous.get(row["case_id"], {}).get("reviewer")
                           else row for row in fresh])
        write_report(directory)
        print(directory)
    elif args.command == "review-template":
        destination = args.directory / ("reviews-structural.json" if args.structural else "reviews-template.json")
        with destination.open("x", encoding="utf-8") as file:
            json.dump(review_template(args.directory, args.structural), file, ensure_ascii=False, indent=2)
    elif args.command == "report":
        print(json.dumps(write_report(args.directory), ensure_ascii=False, indent=2))
    elif args.a and args.out and not args.left and not args.right:
        output = comparison_export(args.a, args.b)
        with args.out.open("x", encoding="utf-8") as file:
            json.dump(output, file, ensure_ascii=False, indent=2, allow_nan=False)
            file.write("\n")
        print(args.out)
    elif args.left and args.right and not args.a and not args.b and not args.out:
        print(json.dumps(compare(load(args.left / "summary.json"), load(args.right / "summary.json")),
                         ensure_ascii=False, indent=2))
    else:
        parser.error("compare 需要 --a 和 --out，--b 可选")


if __name__ == "__main__":
    main()
