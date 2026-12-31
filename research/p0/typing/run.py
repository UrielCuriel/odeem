"""Runs the cases with Pyright, mypy and ty, and compares each line with what it declares.

Each line ends in `# ok: ID` or `# error: ID`. A diagnostic outside an `# error:`
line counts as a failure, so a negative case does not pass because of an unrelated error.

    uv run python research/p0/typing/run.py            # table
    uv run python research/p0/typing/run.py --strict   # fails if `attr` does not pass in Pyright
"""

import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).parent
CASES = sorted((HERE / "cases").glob("*.py"))
MARK = re.compile(r"# (ok|error): (\w+)")


def run(*command: str) -> str:
    done = subprocess.run(command, cwd=HERE, capture_output=True, text=True)
    if done.returncode not in (0, 1):
        sys.exit(f"{command[0]} failed ({done.returncode}):\n{done.stdout}{done.stderr}")
    return done.stdout


def pyright(_: list[str]) -> set[tuple[str, int, str]]:
    data = json.loads(run("pyright", "-p", str(HERE), "--outputjson"))
    return {
        (Path(d["file"]).name, d["range"]["start"]["line"] + 1, d["message"])
        for d in data["generalDiagnostics"]
        if d["severity"] == "error"
    }


def textual(output: str) -> set[tuple[str, int, str]]:
    pattern = re.compile(r"^(?:.*/)?([\w.]+\.py):(\d+):(?:\d+:)? (error.*)$", re.M)
    return {(m[1], int(m[2]), m[3]) for m in pattern.finditer(output)}


def mypy(files: list[str]) -> set[tuple[str, int, str]]:
    return textual(run("mypy", "--strict", *files))


def ty(files: list[str]) -> set[tuple[str, int, str]]:
    command = ("ty", "check", "--output-format", "concise", "--extra-search-path", ".")
    return textual(run(*command, *files))


def main() -> None:
    files = [str(p.relative_to(HERE)) for p in CASES]
    found = {tool.__name__: tool(files) for tool in (pyright, mypy, ty)}
    failed = False
    for case in CASES:
        table: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        expected = {
            n: (m[1], m[2])
            for n, line in enumerate(case.read_text().splitlines(), 1)
            if (m := MARK.search(line))
        }
        for tool, diagnostics in found.items():
            lines = {n: msg for name, n, msg in diagnostics if name == case.name}
            for n, (kind, key) in expected.items():
                if (n in lines) != (kind == "error"):
                    table[key][tool].append(f"L{n} {kind}")
                else:
                    table[key][tool] += []
            for n in lines.keys() - expected.keys():
                table["outside a case"][tool].append(f"L{n} {lines[n][:90]}")
        print(f"\n{case.stem}\n{'case':<15}" + "".join(f"{t:<28}" for t in found))
        for key, row in table.items():
            cells = [("fails: " + ", ".join(row[t])) if row[t] else "passes" for t in found]
            print(f"{key:<15}" + "".join(f"{c:<28}" for c in cells))
            failed |= case.stem == "attr" and bool(row["pyright"])
    if "--strict" in sys.argv and failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
