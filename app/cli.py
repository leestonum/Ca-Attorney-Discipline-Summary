"""Command line: python -m app.cli "Jane Doe"   or   python -m app.cli 123456"""

import argparse
import json
import sys

from .calbar import CalBarClient
from .pipeline import normalize_query, run_report


def main() -> None:
    ap = argparse.ArgumentParser(description="Summarize a California attorney's State Bar discipline record.")
    ap.add_argument("query", help="State Bar number or attorney name")
    ap.add_argument("--profile-only", action="store_true", help="Show what was found on the profile; skip Claude")
    ap.add_argument("--json", metavar="FILE", help="Also save the full result as JSON")
    args = ap.parse_args()

    client = CalBarClient()
    kind, value = normalize_query(args.query)
    if kind == "name":
        results = client.search(value)
        if not results:
            sys.exit("No attorneys found.")
        if len(results) > 1:
            print("Several matches; rerun with a bar number:")
            for r in results:
                print(f"  {r.bar_number:>8}  {r.name}  {r.status}  {r.city}")
            return
        value = results[0].bar_number

    if args.profile_only:
        p = client.profile(value)
        print(json.dumps(p.__dict__, default=lambda o: o.__dict__, indent=2))
        return

    result = run_report(value, client=client, progress=lambda m: print(f"... {m}", file=sys.stderr))
    print(result["report"])
    if args.json:
        with open(args.json, "w") as f:
            json.dump(result, f, indent=2)


if __name__ == "__main__":
    main()
