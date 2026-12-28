#!/usr/bin/env bash
# Install a built file in a clean environment and run the smoke test of its package, first without
# extras and then with each one.
#
# scripts/smoke.sh <package> <file> [core wheel to use instead of the one on PyPI]
set -euo pipefail

package=$1
file=$(realpath "$2")
version=$(uv version --package "$package" --short)
extras=$(uv run --no-project --python 3.14 python -c '
import sys, tomllib
with open(sys.argv[1], "rb") as project:
    print(*tomllib.load(project)["project"].get("optional-dependencies", {}))
' "packages/$package/pyproject.toml")

clean=$(mktemp -d)
trap 'rm -rf "$clean"' EXIT
options=()
if [ $# -gt 2 ]; then
  # An override applies only if the package declares that it needs the core.
  echo "odeem @ file://$(realpath "$3")" > "$clean/core.txt"
  options=(--override "$clean/core.txt")
fi

for extra in "" $extras; do
  echo "== $package $version ${extra:+[$extra] }from $(basename "$file")"
  uv venv --quiet --clear --python 3.14 "$clean/venv"
  uv pip install --quiet --python "$clean/venv" "${options[@]}" \
    "$package${extra:+[$extra]} @ file://$file"
  "$clean/venv/bin/python" "packages/$package/tests/smoke.py" "$version"
done
