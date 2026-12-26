"""Freeze plans and rank reviewed Harbor batches. Run as python -m evaluation.rank."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from evaluation.score import OPENING_YUAN, _task_score, official_score


def require(ok, message):
    if not ok:
        raise ValueError(message)


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"duplicate JSON key: {key}")
        result[key] = value
    return result


def read(path):
    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def write(path, data):
    with path.open("x", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False, allow_nan=False)
        f.write("\n")


def freeze(packages, mode, models, attempts, retries, engineering):
    """Freeze the actual published files. A clean export also checks private seed bindings."""
    from evaluation.export import REGISTRY, export

    require(mode in ("program", "interactive"), "unknown mode")
    require(models and all(m.strip() for m in models) and len(set(models)) == len(models),
            "need distinct model configuration IDs")
    require(attempts > 0 and retries >= 0, "invalid attempt or retry count")
    tasks = {}
    for number, release in sorted(REGISTRY.items()):
        task = release["source"]
        folder = packages / mode / Path(release[mode]["path"]).name
        protocol = read(folder / "protocol.json")
        seeds = protocol["seeds"]
        require(engineering or not set(seeds).intersection(release["seeds"]),
                f"{task}: public sample seeds are for engineering only")
        manifest = folder / "manifest.json"
        with TemporaryDirectory() as tmp:
            fresh = export(number, Path(tmp) / "release", mode=mode, seeds=seeds)
            require(digest(manifest) == digest(fresh / "manifest.json"), f"{task}: release mismatch")
        files = {p.relative_to(folder).as_posix(): digest(p) for p in folder.rglob("*")
                 if p.is_file() and p != manifest}
        require(files == read(manifest)["files"], f"{task}: contents differ from manifest")
        tasks[task] = dict(protocol, manifest_sha256=digest(manifest), C_yuan=OPENING_YUAN[task])
    require(tasks.keys() == OPENING_YUAN.keys(), "release and capital tables disagree")
    return dict(protocol="0.5", mode=mode, engineering_only=engineering, models=models,
                attempts=attempts, max_retries=retries, tasks=tasks)


def template(plan, plan_hash):
    entries = {}
    for model in plan["models"]:
        batches = [dict(task=t, attempt=j, manifest_sha256="",
                        sources=[dict(path="", sha256="", decisions={})])
                   for t in plan["tasks"] for j in range(1, plan["attempts"] + 1)]
        entries[model] = dict(protocol_ok=None, reviewer="", batches=batches)
    return dict(plan_sha256=plan_hash, entries=entries)


def capture(review, base):
    """Index raw files without approving the run or inferring a failure's cause."""
    for entry in review["entries"].values():
        require(entry["protocol_ok"] is None, "capture before protocol signoff")
        for batch in entry["batches"]:
            retry_ids = None
            for source in batch["sources"]:
                affected = retry_ids
                retry_ids = {k for k, v in source.get("decisions", {}).items()
                             if v["status"] == "system_failure"}
                if not source.get("path"):
                    continue
                path = base / source["path"]
                checksum = digest(path)
                require(not source.get("sha256") or checksum == source["sha256"], "evidence changed")
                source["sha256"] = checksum
                raw = read(path)
                if "manifest_sha256" in raw:
                    require(not batch["manifest_sha256"] or batch["manifest_sha256"] == raw["manifest_sha256"],
                            "conflicting package fingerprints")
                    batch["manifest_sha256"] = raw["manifest_sha256"]
                for row in raw["results"]:
                    seed = str(row["seed"])
                    if affected is not None and seed not in affected:
                        continue
                    if row["status"] != "ok" or controller_fault(raw):
                        source.setdefault("decisions", {}).setdefault(seed, dict(
                            status="pending", reason="", evidence=""))


def controller_fault(raw):
    # Harbor can fail even when all individual results look complete.
    return bool(raw.get("harbor_returncode") or raw.get("error")) or (
        raw["status"] not in ("ok", "invalid") and all(
            r["status"] in ("ok", "invalid") for r in raw["results"]))


def validate_batch(raw, plan, spec, expected):
    """Accept only trusted batch output, never a reward scalar or single trial."""
    mode = plan["mode"]
    require(raw["mode"] == mode + "-batch", "wrong batch mode")
    require(raw.get("engineering_only", False) is False, "wrong evidence class")
    for k in ("task_id", "task_version", "world_version"):
        require(raw.get(k, spec[k]) == spec[k], f"wrong {k}")
    require(raw.get("manifest_sha256", spec["manifest_sha256"]) == spec["manifest_sha256"],
            "wrong source manifest")
    require(raw.get("source") != "local_reference", "reference run")
    rows = raw["results"]
    seeds = [row["seed"] for row in rows]
    require(all(type(s) is int for s in seeds) and len(set(seeds)) == len(rows)
            and set(seeds) == expected and raw["planned_seeds"] == len(rows), "wrong or duplicate seeds")
    if mode == "program":
        require(raw["world_version"] == spec["world_version"] and raw["seeds"] == seeds,
                "wrong program market plan")
    else:
        require(raw["decision_kind"] == "model" and raw["engineering_only"] is False
                and raw["task_id"] == spec["task_id"] and raw["task_version"] == spec["task_version"],
                "wrong interactive origin or task")
    status = [r["status"] for r in rows]
    valid, invalid = status.count("ok"), status.count("invalid")
    require((valid, invalid, valid + invalid) ==
            (raw["valid_seeds"], raw["invalid_seeds"], raw["completed_seeds"]), "wrong batch counts")
    if raw["status"] in ("ok", "invalid"):
        require(valid + invalid == len(rows) and raw["status"] == ("invalid" if invalid else "ok"),
                "inconsistent batch status")
    else:
        require(raw["status"] in ("running", "pending", "verifier_error", "infrastructure_error"),
                "unknown batch status")
    for row in rows:
        require(row.get("world_version", spec["world_version"]) == spec["world_version"], "wrong world")
        require(row["status"] in ("invalid", "ok", "verifier_error", "pending", "infrastructure_error"),
                "unknown row status")
        if mode == "program":
            require(row.get("mode", "submission") == "submission", "cannot score action replay")
            require(row.get("strategy_sha256", raw["strategy_sha256"]) == raw["strategy_sha256"],
                    "strategy changed within batch")
        else:
            require(row.get("decision_kind") in (None, "model"), "wrong decision provenance")
        if row["status"] != "ok":
            continue
        require(row["definition_hash"] and row["world_version"] == spec["world_version"]
                and row["completed_rounds"] ==
                row["operating_rounds"] == spec["rounds"] and row["clearing_rounds"] == spec["clearing_rounds"]
                and type(row["operating_gain_fen"]) is int
                and row["settlement"]["operating_gain_fen"] == row["operating_gain_fen"],
                "incomplete or inconsistent settlement")
        if mode == "program":
            require(row["mode"] == "submission" and len(row["strategy_sha256"]) == 64, "missing strategy")
        else:
            require(row["mode"] == "interactive" and row["decision_kind"] == "model", "wrong decision origin")


def resolve(batch, plan, spec, base, audit):
    """A retry can resolve only explicitly adjudicated system failures."""
    require(batch["manifest_sha256"] == spec["manifest_sha256"], "entry manifest mismatch")
    pending = set(spec["seeds"])
    sources = batch["sources"]
    require(1 <= len(sources) <= 1 + plan["max_retries"], "wrong retry count")
    values = {}
    frozen = None
    for index, source in enumerate(sources):
        require(pending, "no authorized retry")
        decisions = source.get("decisions", {})
        missing = source.get("no_submission") is True
        if missing:
            require(not source.get("path") and not source.get("sha256") and not frozen,
                    "missing submission conflicts with archived evidence")
            rows = [dict(seed=s, status="missing") for s in sorted(pending)]
            batch_fault = False
        else:
            path = base / source["path"]
            blob = path.read_bytes()
            key = sha256(blob).hexdigest()
            require(key == source["sha256"], "changed raw evidence")
            raw = json.loads(blob, object_pairs_hook=unique)
            expected = set(spec["seeds"]) if len(raw["results"]) == len(spec["seeds"]) else pending
            validate_batch(raw, plan, spec, expected)
            rows = [r for r in raw["results"] if r["seed"] in pending]
            if plan["mode"] == "program":
                require(not frozen or frozen == raw["strategy_sha256"], "retry changed frozen program")
                frozen = raw["strategy_sha256"]
            batch_fault = controller_fault(raw)
        require(set(decisions) <= {str(s) for s in pending}, "extraneous adjudication")
        for row in rows:
            seed = row["seed"]
            decision = decisions.get(str(seed))
            status = row["status"]
            if decision is not None:
                require(all(isinstance(decision.get(k), str) and decision[k].strip()
                            for k in ("reason", "evidence")), "adjudication requires evidence and reason")
                outcome = decision["status"]
                require(outcome in ("model_failure", "system_failure", "pending"), "unknown ruling")
                if outcome == "model_failure":
                    require(status in ("missing", "invalid") and not batch_fault,
                            "cannot penalize a successful or unresolved system result")
                require(status != "ok" or batch_fault, "cannot override a valid market")
            elif batch_fault or status != "ok":
                outcome = "pending"
            else:
                outcome = row["operating_gain_fen"]
            audit.append(dict(task=batch["task"], attempt=batch["attempt"], seed=seed, retry=index,
                              sha256=source.get("sha256"), definition_hash=row.get("definition_hash"),
                              raw_status=status, decision=decision, result=outcome))
            if outcome != "system_failure":
                pending.remove(seed)
                values[seed] = outcome
    return {s: values.get(s, "system_failure") for s in spec["seeds"]}


def evaluate(plan, entry, base, audit):
    require(entry.get("protocol_ok") is True and entry["reviewer"].strip(), "protocol signoff required")
    attempts = list(range(1, plan["attempts"] + 1))
    records = {}
    for batch in entry["batches"]:
        task, j = batch["task"], batch["attempt"]
        require(task in plan["tasks"] and type(j) is int and j in attempts and (task, j) not in records,
                "unknown or duplicate task/attempt")
        records[task, j] = resolve(batch, plan, plan["tasks"][task], base, audit)

    schedule, results, tasks = {}, {}, {}
    for t, spec in plan["tasks"].items():
        require(all((t, j) in records for j in attempts), f"{t}: missing attempt")
        seeds = spec["seeds"]
        if plan["mode"] == "program":
            schedule[t] = {j: seeds for j in attempts}
            results[t] = {j: records[t, j] for j in attempts}
        else:
            schedule[t] = {s: attempts for s in seeds}
            results[t] = {s: {j: records[t, j][s] for j in attempts} for s in seeds}
    total = official_score(schedule, results, protocol_ok=True)
    valid = positive = count = 0
    for t, groups in results.items():
        batches = [g.values() for g in groups.values()]
        gains = [v for b in batches for v in b if type(v) is int]
        n = sum(map(len, batches))
        wins = sum(v > 0 for v in gains)
        tasks[t] = dict(score=_task_score(t, batches), planned=n, valid=len(gains),
                        model_failures=n-len(gains), profitable=wins)
        valid += len(gains)
        positive += wins
        count += n
    return tasks, dict(score=total, valid_rate=valid/count, profitable_rate=positive/valid if valid else None)


def rank(plan, review, base):
    require(plan["protocol"] == "0.5" and plan["mode"] in ("program", "interactive")
            and type(plan["engineering_only"]) is bool and plan["attempts"] > 0
            and {t: v["C_yuan"] for t, v in plan["tasks"].items()} == OPENING_YUAN,
            "invalid protocol, mode or capital table")
    require(review["entries"].keys() == set(plan["models"]), "unregistered or missing entrant")
    checksums = [s["sha256"] for e in review["entries"].values() for b in e["batches"]
                 for s in b["sources"] if s.get("sha256")]
    require(len(checksums) == len(set(checksums)), "duplicate raw evidence")
    entrants, board = {}, []
    for model, entry in review["entries"].items():
        audit = []
        result = entrants[model] = dict(reviewer=entry.get("reviewer"), audit=audit)
        try:
            tasks, metrics = evaluate(plan, entry, base, audit)
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
            result.update(status="excluded" if entry.get("protocol_ok") is False else "blocked",
                          reason=str(exc))
            continue
        result.update(status="engineering" if plan["engineering_only"] else "eligible", tasks=tasks)
        board.append(dict(model=model, **metrics))
    fingerprints = {}
    for entry in entrants.values():
        if entry["status"] not in ("eligible", "engineering"):
            continue
        for row in entry["audit"]:
            if type(row["result"]) is int:
                key = row["task"], row["seed"]
                require(fingerprints.setdefault(key, row["definition_hash"]) == row["definition_hash"],
                        f"{key}: inconsistent market definition")
    board.sort(key=lambda x: -x["score"])
    for i, row in enumerate(board):
        row["rank"] = board[i-1]["rank"] if i and board[i-1]["score"] == row["score"] else i+1
        row["display_score"] = f'{row["score"]:.2f}'
    return dict(protocol=plan["protocol"], mode=plan["mode"], engineering_only=plan["engineering_only"],
                leaderboard=[] if plan["engineering_only"] else board,
                engineering_results=board if plan["engineering_only"] else [], entrants=entrants)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    f = sub.add_parser("freeze", help="create plan.json and editable review.json in a new directory")
    f.add_argument("--packages", type=Path, required=True)
    f.add_argument("--mode", choices=["program", "interactive"], required=True)
    f.add_argument("--models", nargs="+", required=True)
    f.add_argument("--attempts", type=int, required=True)
    f.add_argument("--max-retries", type=int, required=True)
    f.add_argument("--engineering", action="store_true")
    f.add_argument("--out", type=Path, required=True)
    c = sub.add_parser("capture", help="hash indexed files and list invalid rows before human review")
    c.add_argument("--review", type=Path, required=True)
    c.add_argument("--out", type=Path, required=True)
    r = sub.add_parser("rank")
    r.add_argument("--plan", type=Path, required=True)
    r.add_argument("--review", type=Path, required=True)
    r.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "freeze":
        plan = freeze(args.packages, args.mode, args.models, args.attempts, args.max_retries, args.engineering)
        args.out.mkdir(parents=True, exist_ok=False)
        write(args.out / "plan.json", plan)
        write(args.out / "review.json", template(plan, digest(args.out / "plan.json")))
    elif args.command == "capture":
        require(args.out.parent.resolve() == args.review.parent.resolve(), "keep relative paths in the same folder")
        review = read(args.review)
        capture(review, args.review.parent)
        write(args.out, review)
    else:
        review = read(args.review)
        require(review["plan_sha256"] == digest(args.plan), "review does not match frozen plan")
        report = rank(read(args.plan), review, args.review.parent)
        write(args.out, dict(plan_sha256=review["plan_sha256"], review_sha256=digest(args.review), **report))
        if any(x["status"] == "blocked" for x in report["entrants"].values()):
            raise SystemExit("Unresolved entries withheld. See the audit report.")


if __name__ == "__main__":
    main()
