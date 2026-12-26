#!/usr/bin/env python3
"""Run one independent Harbor/Terminus-2 conversation per seed and aggregate."""
import argparse
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib


INVALID_REWARD = "-1000000000.00"


def mean_yuan(total_fen, count):
    fen, remainder = divmod(abs(total_fen), count)
    if 2 * remainder >= count:
        fen += 1
    sign = "-" if total_fen < 0 else ""
    return f"{sign}{fen // 100}.{fen % 100:02d}"


def manifest_errors(package):
    files = json.loads((package / "manifest.json").read_text(encoding="utf-8"))["files"]
    actual = {p.relative_to(package).as_posix(): p for p in package.rglob("*")
              if p.is_symlink() or p.is_file()}
    actual.pop("manifest.json", None)
    errors = {}
    for name in sorted(files.keys() | actual.keys()):
        path = actual.get(name)
        if path is None:
            errors[name] = "missing file"
        elif name not in files or path.is_symlink():
            errors[name] = "unexpected file or symlink"
        elif hashlib.sha256(path.read_bytes()).hexdigest() != files[name]:
            errors[name] = "different SHA-256"
    return errors


def market_plan(package, config):
    errors = manifest_errors(package)
    if "protocol.json" in errors:
        raise ValueError("identity file differs from the frozen manifest: protocol.json")
    seeds = config["seeds"]
    if (not isinstance(seeds, list) or not seeds or any(type(s) is not int or s < 0 for s in seeds)
            or len(set(seeds)) != len(seeds)):
        raise ValueError("invalid frozen seed list")
    single = (package / "task.toml").is_file()
    tasks = ([package] if single else
             [package / "tasks" / f"market-{idx:03d}" for idx in range(1, len(seeds) + 1)])
    if single and len(seeds) != 1:
        raise ValueError("single task disagrees with the frozen seed count")
    unexpected = {p.parent for p in (package / "tasks").glob("*/task.toml")} - set(tasks)
    if unexpected:
        raise ValueError("unexpected market in task collection")
    plan = {}
    for task, seed in zip(tasks, seeds, strict=True):
        record = dict(seed=seed, world_version=config["world_version"])
        plan[str(task.resolve())] = record
        try:
            prefix = task.relative_to(package).as_posix() + "/"
            own = [name for name in errors if single or name.startswith(prefix)]
            if own:
                record.update(status="verifier_error", reason="frozen file mismatch", files=own)
                for name in own:
                    errors.pop(name)
                continue
            private = task / "environment/private"
            entry = tomllib.loads((task / "task.toml").read_text())["task"]
            if (entry["name"] != config["task_id"] or entry["version"] != config["task_version"]
                    or int((private / "seed.txt").read_text()) != seed
                    or (private / "version.txt").read_text().strip() != config["world_version"]):
                raise ValueError("task metadata differs from the frozen protocol")
        except (OSError, KeyError, ValueError, TypeError) as error:
            record.update(status="verifier_error", reason=str(error))
    if errors:
        raise ValueError("host files differ from frozen manifest: " + ", ".join(errors))
    return plan


def aggregate(package, job):
    """Do not use Harbor's mean of successes or average invalid sentinel values."""
    config = json.loads((package / "protocol.json").read_text(encoding="utf-8"))
    rounds, clearing = config["rounds"], config["clearing_rounds"]
    if type(rounds) is not int or rounds < 1 or type(clearing) is not int or clearing < 0:
        raise ValueError("invalid protocol horizon")
    expected = market_plan(package, config)
    found = {}
    expected_kind = "model"
    for path in sorted(job.glob("*/result.json")):
        result = json.loads(path.read_text())
        configured = result.get("config", {}).get("task", {}).get("path")
        if configured is None:
            continue
        key = str(Path(configured).resolve())
        if key not in expected:
            raise ValueError("unexpected task in this job")
        if key in found:
            raise ValueError("duplicate task attempts; choose a fresh job with no retries")
        if "reason" in expected[key]:
            found[key] = expected[key]
            continue
        row = dict(**expected[key], status="verifier_error", trial=str(path.parent))
        verifier_path = path.parent / "verifier" / "result.json"
        if result.get("exception_info"):
            row["reason"] = result["exception_info"].get("exception_type", "Harbor trial exception")
        elif (result.get("config", {}).get("agent", {}).get("import_path")
              or result.get("config", {}).get("agent", {}).get("name")) != "episode_agent:InteractiveAgent":
            row["reason"] = "trial did not use the planned interactive controller"
        elif verifier_path.is_file():
            verified = json.loads(verifier_path.read_text())
            if (verified.get("seed") != row["seed"]
                    or verified.get("world_version") != row["world_version"]
                    or verified.get("mode") != "interactive"):
                row["reason"] = "verifier result differs from the planned task"
            elif verified.get("status") in ("ok", "invalid"):
                row.update(verified)
                if row["status"] == "ok" and (
                        row.get("completed_rounds") != rounds or row.get("operating_rounds") != rounds
                        or row.get("clearing_rounds") != clearing
                        or type(row.get("operating_gain_fen")) is not int
                        or row.get("decision_kind") != expected_kind):
                    row.update(status="verifier_error", reason="incomplete settlement or wrong decision provenance")
                if row["status"] == "invalid" and row.get("decision_kind") not in (None, expected_kind):
                    row.update(status="verifier_error", reason="wrong decision provenance on invalid trial")
                if row["status"] in ("ok", "invalid"):
                    expected_reward = (Decimal(mean_yuan(row["operating_gain_fen"], 1))
                                       if row["status"] == "ok" else Decimal(INVALID_REWARD))
                    published = ((result.get("verifier_result") or {}).get("rewards") or {}).get("reward")
                    try:
                        reward_matches = (type(published) in (int, float) and published == float(expected_reward)
                                          and Decimal(str(row.get("reward_yuan"))) == expected_reward)
                    except Exception:
                        reward_matches = False
                    if not reward_matches:
                        row.update(status="verifier_error", reason="Harbor reward differs from trusted settlement")
                if row["status"] == "ok":
                    try:
                        decisions = [json.loads(line) for line in
                                     (path.parent / "verifier/decisions.jsonl").read_text().splitlines()]
                        if len(decisions) != rounds:
                            raise ValueError("missing decision evidence")
                        for round_no, record in enumerate(decisions, 1):
                            trajectory = path.parent / "agent-trusted" / f"round-{round_no:03d}" / "trajectory.json"
                            if (record["round"] != round_no or record["decision"]["kind"] != "model"
                                    or type(record["decision"]["model_calls"]) is not int or record["decision"]["model_calls"] < 1
                                    or hashlib.sha256(trajectory.read_bytes()).hexdigest()
                                    != record["decision"]["trajectory_sha256"]):
                                raise ValueError("model response does not match the committed decision")
                    except (OSError, KeyError, ValueError, TypeError) as error:
                        row.update(status="verifier_error", reason=f"model evidence check failed: {error}")
            else:
                row["reason"] = verified.get("reason", "verifier failed")
        else:
            row["reason"] = "missing trusted verifier result"
        found[key] = row
    rows = [found.get(path, {"status": "pending", "reason": "trial not completed", **plan})
            for path, plan in expected.items()]
    valid = sum(row["status"] == "ok" for row in rows)
    invalid = sum(row["status"] == "invalid" for row in rows)
    status = ("verifier_error" if valid + invalid != len(rows)
              else "invalid" if invalid else "ok")
    gain_sum = sum(row["operating_gain_fen"] for row in rows) if status == "ok" else None
    reward = (mean_yuan(gain_sum, len(rows))
              if status == "ok" else INVALID_REWARD if status == "invalid" else None)
    return dict(task_id=config["task_id"], task_version=config["task_version"], mode="interactive-batch", decision_kind="model",
                engineering_only=False, status=status, planned_seeds=len(rows),
                completed_seeds=valid + invalid, valid_seeds=valid, invalid_seeds=invalid,
                operating_gain_sum_fen=gain_sum, reward_yuan=reward,
                aggregation="arithmetic_mean_operating_gain_all_seeds_valid",
                reward_rounding="yuan_2dp_ROUND_HALF_UP", results=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="Harbor/LiteLLM model identifier; calls the model each round")
    parser.add_argument("--output", required=True, type=Path, help="new result directory; existing results are never overwritten")
    parser.add_argument("--concurrency", type=int, default=1, help="independent market containers (default: 1)")
    parser.add_argument("--agent-kwarg", action="append", default=[], help="Harbor model connection/reasoning options, key=value")
    args = parser.parse_args()
    package = Path(__file__).resolve().parent
    if args.output.exists():
        parser.error("output already exists; choose a new directory")
    if args.output.resolve().is_relative_to(package):
        parser.error("place the result directory outside the frozen package")
    if args.concurrency < 1:
        parser.error("concurrency must be positive")
    config = json.loads((package / "protocol.json").read_text(encoding="utf-8"))
    errors = [row["reason"] for row in market_plan(package, config).values() if "reason" in row]
    if errors:
        parser.error("incomplete or inconsistent frozen task collection: " + errors[0])
    executable = shutil.which("harbor")
    if not executable:
        parser.error("install harbor==0.27.0 in this Python environment")
    version = subprocess.run([executable, "--version"], capture_output=True, text=True, check=True).stdout
    if "0.27.0" not in version.split():
        parser.error("this package was validated with harbor==0.27.0")
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=False)
    target = package if (package / "task.toml").is_file() else package / "tasks"
    command = [executable, "run", "-p", str(target), "-a", "episode_agent:InteractiveAgent",
               "--jobs-dir", str(args.output), "--job-name", "harbor",
               "--n-concurrent", str(args.concurrency), "--max-retries", "0", "--n-attempts", "1"]
    command += ["--model", args.model]
    for option in args.agent_kwarg:
        command += ["--agent-kwarg", option]
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = str(package) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    # Provider keys stay in the host's inherited environment. Do not serialize
    # credentials in command/config files; pass them through provider env vars.
    with (args.output / "harbor.log").open("w") as log:
        completed = subprocess.run(command, cwd=package, env=env, stdout=log, stderr=subprocess.STDOUT)
    result = aggregate(package, args.output / "harbor")
    result["harbor_returncode"] = completed.returncode
    if completed.returncode != 0:
        result.update(status="verifier_error", reward_yuan=None,
                      reason="Harbor command did not complete successfully; inspect harbor.log")
    (args.output / "aggregate.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    if result["reward_yuan"] is not None:
        pending = args.output / "reward.tmp"
        pending.write_text(result["reward_yuan"] + "\n")
        pending.replace(args.output / "reward.txt")
    print(json.dumps({key: result[key] for key in ("status", "planned_seeds", "valid_seeds", "reward_yuan")},
                     ensure_ascii=False))
    print(args.output / "aggregate.json")
    return 0 if result["status"] == "ok" else 2 if result["status"] == "invalid" else 1


if __name__ == "__main__":
    sys.exit(main())
