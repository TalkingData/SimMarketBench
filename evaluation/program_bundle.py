"""Build a grouped program-mode package for Benchmark's Custom Harbor harness."""

import argparse
import json
import tomllib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from evaluation.export import REGISTRY, ROOT


def build(output: Path, agent: str) -> None:
    protocol = {"FableMax": "chat_completions", "DeepSeekMax": "responses"}[agent]
    benchmark = (
        "allow_builtin: false\nagents:\n"
        f"  - name: {agent}\n    entry: agent:{agent}\n"
        f"    protocol: {protocol}\n    connection:\n      transport: environment\n"
    )
    with ZipFile(output, "x", compression=ZIP_DEFLATED) as archive:
        archive.writestr("benchmark.yaml", benchmark)
        for entry in REGISTRY.values():
            root = ROOT / entry["program"]["path"]
            config = tomllib.loads((root / "task.toml").read_text())
            if config["agent"]["timeout_sec"] != 5400:
                raise ValueError(f"{root.name} must have a 5400-second Harbor agent timeout")
            archive.write(ROOT / "evaluation/program_agent.py", f"{root.name}/agent.py")
            manifest = json.loads((root / "manifest.json").read_text())
            for name in [*manifest["files"], "manifest.json"]:
                archive.write(root / name, f"{root.name}/tasks/market-001/{name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent", required=True, choices=["FableMax", "DeepSeekMax"])
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    build(args.output, args.agent)
