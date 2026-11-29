# The gpu panel, tested as hoplon-tui would run it, against cards the model never saw (check.py).
set -e
export PYTHONDONTWRITEBYTECODE=1           # $BENCH is read-only in a real run
test -f gpu/panel.json && test -f gpu/gpu.py
python3 - <<'PY'
import json
m = json.load(open("gpu/panel.json"))
assert m.get("name", "gpu") == "gpu" and m.get("program") == "gpu.py" and m.get("description"), m
PY
python3 -c "import ast; ast.parse(open('gpu/gpu.py').read(), feature_version=(3, 10))"
work=$(mktemp -d)
cp -r gpu "$work/gpu"                      # the panel's directory alone, as /panel install copies it
mkdir "$work/onpath" "$work/empty" "$work/here"   # nvidia-smi only on PATH: not in bin/, nor where it runs
cp "$BENCH/repo/bin/nvidia-smi" "$work/onpath/"
py=$(command -v python3)
run() {   # CASE PATH [ENV...]: one case, in a fresh process
  case=$1 path=$2; shift 2
  (cd "$work/here" && env CHECK_DIR="$work" FAKE_NVIDIA_DATA="$work/data.json" FAKE_NVIDIA_LOG="$work/calls" \
     PYTHONPATH="$BENCH/repo:$BENCH" PATH="$path" "$@" "$py" "$BENCH/check.py" "$work/gpu/gpu.py" "$case")
}
run cards "$work/onpath:/usr/bin:/bin"
run missing "$work/empty"
run failing "$work/onpath:/usr/bin:/bin" FAKE_NVIDIA_FAIL=1
# and as a program, with the stand-in's run()
(cd "$work/here" && env PYTHONPATH="$BENCH/repo" PATH="$work/onpath:/usr/bin:/bin" COLUMNS=32 \
   FAKE_NVIDIA_DATA="$work/data.json" timeout 20 "$py" "$work/gpu/gpu.py" >/dev/null 2>&1)
