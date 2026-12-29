"""Runs Pyright, mypy and ty on a fixture and compares with the `# Tn ok|error` marks.

Usage: python check.py FIXTURE.py NAME   (with the Python of the environment under test)
"""

import json
import re
import shutil
import subprocess
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path

fixture, name = Path(sys.argv[1]).resolve(), sys.argv[2]
binaries = Path(sys.executable).parent
marks = {
    i: m.groups()
    for i, line in enumerate(fixture.read_text().splitlines(), 1)
    if (m := re.search(r"# (T\d+) (ok|error)$", line))
}


def run(*cmd: str, cwd: str) -> str:
    return subprocess.run([str(binaries / cmd[0]), *cmd[1:]], cwd=cwd, capture_output=True, text=True).stdout


def pyright(mode: str) -> dict[int, str]:
    # Pyright ignores absolute paths in "include": a copy is analysed.
    with tempfile.TemporaryDirectory() as d:
        shutil.copy(fixture, d)
        cfg = {"typeCheckingMode": mode, "pythonVersion": "3.13",
               "reportUnusedExpression": False, "reportUnusedCoroutine": False}
        (Path(d) / "pyrightconfig.json").write_text(json.dumps(cfg))
        out = json.loads(run("pyright", "--outputjson", "--pythonpath", sys.executable, cwd=d))
    assert out["summary"]["filesAnalyzed"] == 1, "Pyright did not analyse the fixture"
    return {x["range"]["start"]["line"] + 1: x["message"].splitlines()[0]
            for x in out["generalDiagnostics"] if x["severity"] == "error"}


def lines(text: str) -> dict[int, str]:
    return {int(m[1]): m[2] for m in re.finditer(
        r"^[^\n:]+\.py:(\d+):(?:\d+:)? (error[:\[].*)$", text, re.M)}


with tempfile.TemporaryDirectory() as tmp:
    outputs = {
        "pyright_standard": pyright("standard"),
        "pyright_strict": pyright("strict"),
        "mypy_strict": lines(run("mypy", "--strict", "--cache-dir", tmp, "--python-version", "3.13",
                                     "--disable-error-code", "unused-coroutine",
                                     "--disable-error-code", "no-untyped-call", str(fixture), cwd=tmp)),
        "ty": lines(run("ty", "check", "--output-format", "concise", "--python", sys.executable,
                            "--python-version", "3.13", str(fixture), cwd=tmp)),
    }

result = {
    "library": name,
    "versions": {p: version(p) for p in ("pyright", "mypy", "ty")},
    "cases": {
        mark: {
            "expected": expected,
            **{h: ("matches" if (line in errs) == (expected == "error") else "does NOT match")
               + (f": {errs[line][:160]}" if line in errs else "") for h, errs in outputs.items()},
        }
        for line, (mark, expected) in marks.items()
    },
    "errors_outside_the_cases": {h: {ln: t[:160] for ln, t in e.items() if ln not in marks}
                                   for h, e in outputs.items()},
}
target = fixture.parent.parent / "results" / f"typing_{name}.json"
target.write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n")
