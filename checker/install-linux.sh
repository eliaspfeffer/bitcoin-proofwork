#!/usr/bin/env bash
# Build the isolated checker image on the disposable x86-64 GitHub-hosted runner.
set -euo pipefail

build_dir=$(mktemp -d)
trap 'rm -rf -- "$build_dir"' EXIT
cd "$build_dir"
curl -fsSL --retry 3 -o lean.tar.zst \
  https://github.com/leanprover/lean4/releases/download/v4.8.0/lean-4.8.0-linux.tar.zst
echo 'c1c6b8c431e0358de4ee75be3a1ced682fb6cedcef63c153adf268d267711a20  lean.tar.zst' | sha256sum --check
tar --zstd -xf lean.tar.zst
mkdir -p image
python3 - <<'PY'
from pathlib import Path
import os
import re
import shutil
import subprocess

release = Path("lean-4.8.0-linux").resolve()
image = Path("image/rootfs")


def copy(src, dest):
    target = image / str(dest).lstrip("/")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, target)


binary = release / "bin/lean"
lib = release / "lib/lean"
for f in [binary, *lib.rglob("*.olean")]:
    copy(f, Path("/opt/lean") / f.relative_to(release))

# ldd resolves the complete dependency graph for this checksum-pinned binary.
deps = subprocess.check_output(["ldd", binary], text=True)
if "not found" in deps:
    raise RuntimeError("A Lean runtime library is missing on the builder.")
for value in re.findall(r"(?:=>\s+|^\s*)(/\S+)\s+\(", deps, re.MULTILINE):
    src = Path(value)
    normalized = Path(os.path.normpath(src))
    dest = (Path("/opt/lean") / normalized.relative_to(release)
            if normalized.is_relative_to(release) else normalized)
    copy(src, dest)
PY
cat > image/Dockerfile <<'DOCKER'
FROM scratch
COPY rootfs/ /
WORKDIR /
USER 65534:65534
DOCKER
docker build --network=none --tag proofwork-lean:4.8.0 image
docker run --rm --network=none --read-only proofwork-lean:4.8.0 /opt/lean/bin/lean --version
