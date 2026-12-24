"""Ejecuta Pyright, mypy y ty sobre un fixture y compara con las marcas `# Tn ok|error`.

Uso: python verificar.py FIXTURE.py NOMBRE   (con el Python del entorno a evaluar)
"""

import json
import re
import shutil
import subprocess
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path

fixture, nombre = Path(sys.argv[1]).resolve(), sys.argv[2]
binarios = Path(sys.executable).parent
marcas = {
    i: m.groups()
    for i, linea in enumerate(fixture.read_text().splitlines(), 1)
    if (m := re.search(r"# (T\d+) (ok|error)$", linea))
}


def correr(*cmd: str, cwd: str) -> str:
    return subprocess.run([str(binarios / cmd[0]), *cmd[1:]], cwd=cwd, capture_output=True, text=True).stdout


def pyright(modo: str) -> dict[int, str]:
    # Pyright ignora rutas absolutas en "include": se analiza una copia.
    with tempfile.TemporaryDirectory() as d:
        shutil.copy(fixture, d)
        cfg = {"typeCheckingMode": modo, "pythonVersion": "3.13",
               "reportUnusedExpression": False, "reportUnusedCoroutine": False}
        (Path(d) / "pyrightconfig.json").write_text(json.dumps(cfg))
        sal = json.loads(correr("pyright", "--outputjson", "--pythonpath", sys.executable, cwd=d))
    assert sal["summary"]["filesAnalyzed"] == 1, "Pyright no analizó el fixture"
    return {x["range"]["start"]["line"] + 1: x["message"].splitlines()[0]
            for x in sal["generalDiagnostics"] if x["severity"] == "error"}


def lineas(texto: str) -> dict[int, str]:
    return {int(m[1]): m[2] for m in re.finditer(
        r"^[^\n:]+\.py:(\d+):(?:\d+:)? (error[:\[].*)$", texto, re.M)}


with tempfile.TemporaryDirectory() as tmp:
    salidas = {
        "pyright_standard": pyright("standard"),
        "pyright_strict": pyright("strict"),
        "mypy_strict": lineas(correr("mypy", "--strict", "--cache-dir", tmp, "--python-version", "3.13",
                                     "--disable-error-code", "unused-coroutine",
                                     "--disable-error-code", "no-untyped-call", str(fixture), cwd=tmp)),
        "ty": lineas(correr("ty", "check", "--output-format", "concise", "--python", sys.executable,
                            "--python-version", "3.13", str(fixture), cwd=tmp)),
    }

resultado = {
    "biblioteca": nombre,
    "versiones": {p: version(p) for p in ("pyright", "mypy", "ty")},
    "casos": {
        marca: {
            "esperado": esperado,
            **{h: ("cumple" if (linea in errs) == (esperado == "error") else "NO cumple")
               + (f": {errs[linea][:160]}" if linea in errs else "") for h, errs in salidas.items()},
        }
        for linea, (marca, esperado) in marcas.items()
    },
    "errores_fuera_de_los_casos": {h: {ln: t[:160] for ln, t in e.items() if ln not in marcas}
                                   for h, e in salidas.items()},
}
destino = fixture.parent.parent / "resultados" / f"tipado_{nombre}.json"
destino.write_text(json.dumps(resultado, indent=1, ensure_ascii=False) + "\n")
