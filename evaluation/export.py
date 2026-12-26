"""Reissue the pinned Harbor bundles with organizer-selected markets."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = json.loads((ROOT / "registry.json").read_bytes())
RELEASES = {n: SimpleNamespace(source=r["source"], seeds=r["seeds"]) for n,r in REGISTRY.items()}

def export(number, output, *, mode, seeds=None):
    entry = REGISTRY[number]
    manifest = ROOT / entry[mode]["path"] / "manifest.json"
    if sha256(manifest.read_bytes()).hexdigest() != entry[mode]["manifest_sha256"]:
        raise ValueError("reference manifest changed")
    return _export_archive(manifest.parent, output, mode=mode, seeds=seeds)

def validate_seeds(seeds):
    seeds = list(seeds)
    if not seeds or any(type(seed) is not int or seed < 0 for seed in seeds) or len(set(seeds)) != len(seeds):
        raise ValueError("expected distinct nonnegative integer market seeds")
    return seeds

def _json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

def _export_archive(frozen, output, *, mode, seeds):
    """Reissue published bytes, including the original verifier, with the requested markets."""
    if mode not in ("program", "interactive"):
        raise ValueError("expected program or interactive mode")
    output = Path(output).resolve()
    if output.is_relative_to(frozen.resolve()) or (output.exists() and
            (not output.is_dir() or any(output.iterdir()))):
        raise ValueError(f"choose a new or empty export directory outside the archive: {output}")
    manifest = json.loads((frozen / "manifest.json").read_bytes())
    protocol = json.loads((frozen / "protocol.json").read_bytes())
    original = protocol["seeds"]
    seeds = original if seeds is None else validate_seeds(seeds)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temp:
        package = Path(temp) / "release"
        for name, expected in manifest["files"].items():
            file = frozen / name
            if sha256(file.read_bytes()).hexdigest() != expected:
                raise ValueError(f"archived file does not match its published digest: {file}")
            target = package / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, target)
        if seeds == original:
            shutil.copy2(frozen / "manifest.json", package / "manifest.json")
        else:
            protocol["seeds"] = seeds
            _json(package / "protocol.json", protocol)
            if mode == "program":
                _json(package / "environment/private/seeds.json", seeds)
                if len(seeds) != len(original):
                    config = package / "task.toml"
                    prefix = '[verifier]\nuser = "root"\ntimeout_sec = '
                    content = config.read_text()
                    old = f"{prefix}{360.0 * len(original)}\n"
                    if old not in content:
                        raise ValueError("unrecognized archived program verifier timeout")
                    config.write_text(content.replace(old, f"{prefix}{360.0 * len(seeds)}\n"))
            else:
                tasks = package / "tasks"
                for i, seed in enumerate(seeds, 1):
                    market = tasks / f"market-{i:03d}"
                    if not market.exists():
                        shutil.copytree(tasks / "market-001", market)
                    (market / "environment/private/seed.txt").write_text(f"{seed}\n")
                for i in range(len(seeds) + 1, len(original) + 1):
                    shutil.rmtree(tasks / f"market-{i:03d}")
            _json(package / "manifest.json", {"mode": mode, "files": {
                p.relative_to(package).as_posix(): sha256(p.read_bytes()).hexdigest()
                for p in sorted(package.rglob("*")) if p.is_file()}})
        package.rename(output)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("number", choices=sorted(RELEASES))
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--mode", default="program", choices=("program", "interactive"))
    parser.add_argument("--seeds", nargs="+", type=int)
    args = parser.parse_args()
    print(export(args.number, args.output, mode=args.mode, seeds=args.seeds))


if __name__ == "__main__":
    main()
