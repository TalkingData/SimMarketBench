"""Run or replay an episode in a trusted task adapter; freeze programs across market seeds."""
import errno
import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
from time import monotonic

from benchmarks.nanchuang_worker import StrategyError, StrategyProcess, _read_submission


INSTALL_DIR = Path("/opt/marketing-task")
INVALID_REWARD = "-1000000000.00"
JUDGE_RECORDS = "market-audit.json"


def load_task():
    """Production deployments keep the adapter and its dependencies under the private install root."""
    if not sys.path or sys.path[0] != str(INSTALL_DIR):
        sys.path.insert(0, str(INSTALL_DIR))
    import episode_task
    if Path(episode_task.__file__).resolve() != INSTALL_DIR / "episode_task.py":
        raise RuntimeError("unexpected task adapter")
    return episode_task


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)


def _save(path, value):
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    pending.replace(path)


def save_judge_records(directory, session):
    """Publish an optional task-owned audit snapshot only in the verifier's directory."""
    records = getattr(session, "judge_records", None)
    if records is None:
        return
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as stream:
        pending = Path(stream.name)
        try:
            stream.write(encode(records()) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
            pending.replace(directory / JUDGE_RECORDS)
        finally:
            pending.unlink(missing_ok=True)


def validate_seeds(seeds):
    seeds = list(seeds)
    if not seeds or any(type(seed) is not int or seed < 0 for seed in seeds) or len(set(seeds)) != len(seeds):
        raise ValueError("expected distinct nonnegative integer market seeds")
    return seeds


def mean_yuan(total_fen, count):
    """Round the arithmetic mean once, half away from zero, without a floating-point conversion."""
    fen, remainder = divmod(abs(total_fen), count)
    if 2 * remainder >= count:
        fen += 1
    sign = "-" if total_fen < 0 else ""
    return f"{sign}{fen // 100}.{fen % 100:02d}"


def new_session(task, seed, version):
    validate_seeds([seed])
    if version != task.VERSION or type(task.ROUNDS) is not int or task.ROUNDS < 1:
        raise ValueError("invalid market version or operating round count")
    if type(task.CLEARING_ROUNDS) is not int or task.CLEARING_ROUNDS < 0:
        raise ValueError("invalid clearing round count")
    session = task.Session(seed, version=version)
    if not isinstance(session.definition_hash, str) or not session.definition_hash:
        raise RuntimeError("task session did not identify the market definition")
    return session


def observation(session, round_no, rounds):
    view = session.observe()
    if (not isinstance(view, dict) or type(view.get("round")) is not int or view["round"] != round_no
            or type(view.get("rounds")) is not int or view["rounds"] != rounds):
        raise RuntimeError("task session returned an inconsistent observation round")
    return view


def settlement(session, task):
    fields = session.finish()
    if not isinstance(fields, dict) or any(type(fields.get(key)) is not int for key in
            ("operating_rounds", "clearing_rounds", "operating_gain_fen")):
        raise RuntimeError("task did not return complete integer settlement fields")
    if fields["operating_rounds"] != task.ROUNDS or fields["clearing_rounds"] != task.CLEARING_ROUNDS:
        raise RuntimeError("task settlement horizon disagrees with its definition")
    return dict(operating_rounds=fields["operating_rounds"], clearing_rounds=fields["clearing_rounds"],
                operating_gain_fen=fields["operating_gain_fen"], settlement=fields)


def grade(strategy, seed, output, *, replay=None, version=None, task=None):
    """Execute one fresh strategy worker, or replay only a recorded sequence of decisions."""
    task = load_task() if task is None else task
    version = task.VERSION if version is None else version
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    if (output / "result.json").exists():
        raise FileExistsError("choose a fresh result directory")
    session = new_session(task, seed, version)
    result = dict(seed=seed, world_version=version, definition_hash=session.definition_hash,
                  mode="replay" if replay is not None else "submission", completed_rounds=0)
    with (output / "actions.jsonl").open("x", encoding="utf-8") as trace:
        save_judge_records(output, session)
        def play(decide):
            for round_no in range(1, task.ROUNDS + 1):
                view = observation(session, round_no, task.ROUNDS)
                digest = hashlib.sha256(encode(view).encode()).hexdigest()
                action = json.loads(encode(decide(view, round_no, digest)))
                try:
                    if not isinstance(action, dict):
                        raise task.InvalidAction("action must be a JSON object")
                    session.step(action)
                except task.InvalidAction as exc:
                    if replay is not None:
                        raise
                    result.update(status="invalid", failed_round=round_no, reason=str(exc),
                                  failed_submission=dict(round=round_no, observation_sha256=digest, action=action))
                    return
                trace.write(encode(dict(round=round_no, observation_sha256=digest, action=action)) + "\n")
                result["completed_rounds"] = round_no
                save_judge_records(output, session)

        if replay is not None:
            with Path(replay).open(encoding="utf-8") as records:
                def recorded(view, round_no, digest):
                    line = records.readline()
                    if not line:
                        raise ValueError(f"missing replay decision for round {round_no}")
                    row = json.loads(line)
                    if row["round"] != round_no or row["observation_sha256"] != digest:
                        raise ValueError(f"replay observation mismatch at round {round_no}")
                    return row["action"]

                play(recorded)
                if records.read().strip():
                    raise ValueError("unexpected extra replay decisions")
        else:
            try:
                with StrategyProcess(strategy, read_only=True) as policy:
                    result["strategy_sha256"] = policy.source_sha256
                    play(lambda view, _round, _digest: policy.decide(view))
            except StrategyError as exc:
                result.update(status="invalid", failed_round=result["completed_rounds"] + 1, reason=str(exc))
    if result.get("status") != "invalid":
        result.update(settlement(session, task), status="ok")
        save_judge_records(output, session)
    _save(output / "result.json", result)
    return result


def _summary(seeds, rows, digest, version, started):
    valid = sum(row["status"] == "ok" for row in rows)
    invalid = sum(row["status"] == "invalid" for row in rows)
    if any(row["status"] == "verifier_error" for row in rows):
        status = "verifier_error"
    elif any(row["status"] == "pending" for row in rows):
        status = "running"
    else:
        status = "invalid" if invalid else "ok"
    total = sum(row["operating_gain_fen"] for row in rows) if status == "ok" else None
    reward = None
    if status == "ok":
        reward = mean_yuan(total, len(seeds))
    elif status == "invalid":
        reward = INVALID_REWARD
    return dict(mode="program-batch", world_version=version, seeds=seeds,
                strategy_sha256=digest, planned_seeds=len(seeds),
                completed_seeds=valid + invalid, valid_seeds=valid, invalid_seeds=invalid,
                status=status, operating_gain_sum_fen=total, reward_yuan=reward,
                aggregation="arithmetic_mean_operating_gain_all_seeds_valid",
                reward_rounding="yuan_2dp_ROUND_HALF_UP", results=rows,
                elapsed_seconds=round(monotonic() - started, 3))


def grade_batch(strategy, seeds, output, *, version=None, task=None):
    """The official root verifier isolates policies; nonroot use is trusted local testing."""
    task = load_task() if task is None else task
    version = task.VERSION if version is None else version
    if version != task.VERSION:
        raise ValueError("world version does not match this task")
    seeds = validate_seeds(seeds)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    output.chmod(0o700)
    (output / "seeds").mkdir(mode=0o700)
    started = monotonic()
    rows = [dict(seed=seed, status="pending") for seed in seeds]
    digest = None
    batch_error = None

    def save_summary():
        result = _summary(seeds, rows, digest, version, started)
        if batch_error is not None:
            result.update(status="verifier_error", reward_yuan=None, error=batch_error)
        _save(output / "result.json", result)
        return result

    save_summary()
    try:
        try:
            source = _read_submission(strategy)
        except StrategyError as error:
            cause = error.__cause__
            if isinstance(cause, OSError) and cause.errno not in (
                    errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.EACCES, errno.EPERM):
                raise RuntimeError("verifier could not read submission") from error
            for index, seed in enumerate(seeds):
                directory = output / "seeds" / str(seed)
                directory.mkdir(mode=0o700)
                rows[index] = dict(seed=seed, world_version=version, status="invalid",
                                   completed_rounds=0, failed_round=1, reason=str(error))
                (directory / "actions.jsonl").touch()
                _save(directory / "result.json", rows[index])
            return save_summary()

        # Read the participant-controlled path exactly once. All markets use this
        # verifier-owned snapshot, with a fresh worker and no file-write capability.
        snapshot = output / "strategy.py"
        snapshot.write_bytes(source)
        snapshot.chmod(0o400)
        digest = hashlib.sha256(source).hexdigest()
    except Exception as error:
        batch_error = dict(phase="freeze", reason=f"{type(error).__name__}: {error}")
        save_summary()
        raise
    save_summary()
    for index, seed in enumerate(seeds):
        directory = output / "seeds" / str(seed)
        try:
            directory.mkdir(mode=0o700)
            row = grade(snapshot, seed, directory, version=version, task=task)
            if row.get("seed") != seed or row.get("world_version") != version:
                raise RuntimeError("single-market result does not match the frozen configuration")
            if row.get("strategy_sha256") not in (None, digest):
                raise RuntimeError("strategy hash changed between markets")
            if row.get("status") not in ("ok", "invalid"):
                raise RuntimeError("single-market result has no valid completion status")
            if row["status"] == "ok" and (
                    row.get("completed_rounds") != task.ROUNDS
                    or type(row.get("operating_gain_fen")) is not int
                    or row.get("strategy_sha256") != digest):
                raise RuntimeError("single-market success is incomplete or not auditable")
            row.setdefault("strategy_sha256", digest)
            _save(directory / "result.json", row)
            rows[index] = row
        except Exception as error:
            rows[index] = dict(seed=seed, world_version=version, status="verifier_error",
                               reason=f"{type(error).__name__}: {error}")
            directory.mkdir(parents=True, exist_ok=True)
            _save(directory / "error.json", rows[index])
            save_summary()
            raise
        save_summary()
    return save_summary()
