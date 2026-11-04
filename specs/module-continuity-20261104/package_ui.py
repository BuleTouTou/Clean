"""Package the already-built UI without backend code or credentials."""
from pathlib import Path
import argparse
import hashlib
import json
import re
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[2]
RELEASE = "module-continuity-20261104"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    assert re.fullmatch(r"[0-9a-f]{40}", commit)
    dist = ROOT / "frontend/dist"
    assert (dist / "index.html").is_file()
    marker = {"uiRelease": RELEASE, "apiVersion": "0.2.23", "sourceCommit": commit}
    (dist / "release.json").write_text(json.dumps(marker, indent=2) + "\n")
    files = {}
    for path in sorted(dist.rglob("*")):
        if path.is_file():
            assert not path.is_symlink()
            name = path.relative_to(ROOT).as_posix()
            assert name in {"frontend/dist/index.html", "frontend/dist/release.json"} or name.startswith("frontend/dist/assets/")
            files[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest = {**marker, "commit": commit, "files": files}
    manifest_path = args.output.with_suffix(".manifest.json")
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    assert not args.output.exists(), "Refusing to overwrite a package"
    with tarfile.open(args.output, "w:gz") as archive:
        for name in files:
            archive.add(ROOT / name, arcname=name, recursive=False)
        archive.add(manifest_path, arcname="manifest.json")
        archive.add(Path(__file__).with_name("deploy_ui.py"), arcname="deploy_ui.py")
    print(json.dumps({"package": str(args.output), "commit": commit, "files": len(files), "bytes": args.output.stat().st_size}))


if __name__ == "__main__":
    main()
