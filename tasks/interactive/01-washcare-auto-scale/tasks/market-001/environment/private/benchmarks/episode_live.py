"""Run one trusted live market, then independently replay its committed decisions."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import sys
import tempfile

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmarks.episode_runner import (
    INSTALL_DIR, INVALID_REWARD, JUDGE_RECORDS, encode, grade, load_task, mean_yuan, new_session,
    observation, save_judge_records, settlement,
)


STATE_DIR = Path("/var/lib/marketing-task/interactive")
PUBLIC_DIR = Path("/usr/local/share/marketing-task/live")
EVIDENCE = ("observations.jsonl", "actions.jsonl", "decisions.jsonl")
MAX_REQUEST = 2 * 1024 * 1024
MAX_RESPONSE = 8 * 1024 * 1024


def _hash(value):
    return hashlib.sha256(encode(value).encode("utf-8")).hexdigest()


def _publish(path, content, mode=0o600):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     delete=False) as stream:
        pending = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


def _save(path, value, mode=0o600):
    _publish(path, encode(value) + "\n", mode)


def _append(path, row):
    with path.open("a", encoding="utf-8") as stream:
        stream.write(encode(row) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def _load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _rows(path):
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream]


def _private(path, *, create=False):
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) & 0o077):
        raise RuntimeError(f"expected an owner-only verifier directory: {path}")


def _kind(decision):
    if not isinstance(decision, dict):
        raise ValueError("missing trusted decision metadata")
    calls = decision.get("model_calls")
    trajectory = decision.get("trajectory_sha256")
    if (decision.get("kind") != "model" or type(calls) is not int or calls < 1
            or not all(isinstance(decision.get(k), str) and decision[k].strip()
                       for k in ("agent", "model"))
            or not isinstance(trajectory, str) or not re.fullmatch("[0-9a-f]{64}", trajectory)):
        raise ValueError("missing trusted model-call evidence")
    return "model"


def _decision_digest(request):
    return _hash([request.get(key) for key in ("round", "observation_sha256", "action", "decision")])


class LiveMarket:
    """Single writer behind a root-only socket. Its journal must never be reused."""

    def __init__(self, directory, seed, version, *, public_dir=None, task=None):
        self.directory = Path(directory)
        _private(self.directory, create=True)
        self.public = Path(public_dir) if public_dir is not None else None
        self.task = load_task() if task is None else task
        self.round_no = 1
        self.observation = None
        self.receipts = {}
        self.kind = None
        self.result = dict(mode="interactive", seed=seed, world_version=version,
                           status="running", completed_rounds=0)
        if any((self.directory / name).exists() for name in (*EVIDENCE, JUDGE_RECORDS, "result.json", "error.json")):
            raise RuntimeError("refusing to reset a previously started market")
        try:
            for name in EVIDENCE:
                (self.directory / name).touch(mode=0o600, exist_ok=False)
            if self.public is not None:
                self.public.mkdir(mode=0o755, parents=True, exist_ok=True)
                history = self.public / "history"
                history.mkdir(mode=0o755, exist_ok=True)
                for path in (self.public, history):
                    info = path.lstat()
                    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
                        raise RuntimeError("live observations directory has unexpected owner or type")
                    path.chmod(0o755)
                if any(history.iterdir()) or (self.public / "observation.json").exists():
                    raise RuntimeError("refusing to reuse public observations from another market")
            self.session = new_session(self.task, seed, version)
            save_judge_records(self.directory, self.session)
            self.result["definition_hash"] = self.session.definition_hash
            self._persist()
        except Exception as exc:
            self._infrastructure_error(exc)
            raise

    def _persist(self):
        _save(self.directory / "result.json", self.result)

    def _infrastructure_error(self, exc):
        self.result.update(status="infrastructure_error", reason=f"{type(exc).__name__}: {exc}")
        _save(self.directory / "error.json", self.result)
        self._persist()

    def _public_status(self):
        status = self.result["status"]
        reply = {"status": status, "completed_rounds": self.result["completed_rounds"]}
        if status == "invalid":
            reply["reason"] = self.result["reason"]
        elif status == "infrastructure_error":
            reply["reason"] = "market service unavailable"
        return reply

    def _observe(self):
        if self.observation is None:
            view = observation(self.session, self.round_no, self.task.ROUNDS)
            row = dict(round=self.round_no, observation_sha256=_hash(view), observation=view)
            _append(self.directory / "observations.jsonl", row)
            if self.public is not None:
                _save(self.public / "history" / f"round-{self.round_no:03d}.json", view, 0o444)
                _save(self.public / "observation.json", view, 0o444)
            self.observation = row
        return dict(status="running", **self.observation)

    def _submit(self, req):
        if self.observation is None or req.get("observation_sha256") != self.observation["observation_sha256"]:
            return dict(status="rejected", reason="observe this round before submitting its decision")
        try:
            kind = _kind(req.get("decision"))
        except ValueError as exc:
            return dict(status="rejected", reason=str(exc))
        if self.kind is not None and kind != self.kind:
            return dict(status="rejected", reason="decision mode cannot change within a market")
        self.result["decision_kind"] = kind
        action = req.get("action")
        base = dict(round=self.round_no, observation_sha256=self.observation["observation_sha256"])
        row = dict(**base, action=action)
        receipt = dict(**base, status="running")
        try:
            if not isinstance(action, dict):
                raise self.task.InvalidAction("action must be a JSON object")
            self.session.step(json.loads(encode(action)))
        except self.task.InvalidAction as exc:
            if kind == "model" and req.get("allow_retry") is True:
                # A validator may have mutated private state before raising.
                # Rebuild only on rejection, using the same journal as verification.
                session = new_session(self.task, self.result["seed"], self.result["world_version"])
                for committed in _rows(self.directory / "actions.jsonl"):
                    view = observation(session, committed["round"], self.task.ROUNDS)
                    if _hash(view) != committed["observation_sha256"]:
                        raise RuntimeError("opening changed during retry replay")
                    session.step(committed["action"])
                view = observation(session, self.round_no, self.task.ROUNDS)
                if _hash(view) != base["observation_sha256"]:
                    raise RuntimeError("retry did not restore the current opening")
                self.session = session
                self.observation["observation"] = view
                return dict(**base, status="retry", reason=str(exc))
            self.result.update(status="invalid", failed_round=self.round_no, reason=str(exc),
                               failed_submission=dict(**row, decision=req["decision"]))
            self._persist()
            receipt.update(status="invalid", reason=str(exc))
        else:
            self.kind = kind
            _append(self.directory / "actions.jsonl", row)
            _append(self.directory / "decisions.jsonl",
                    dict(**base, action_sha256=_hash(action), decision=req["decision"]))
            self.result["completed_rounds"] = self.round_no
            if self.round_no == self.task.ROUNDS:
                self.result.update(settlement(self.session, self.task), status="ok")
                receipt["status"] = "ok"
            save_judge_records(self.directory, self.session)
            self._persist()
            self.round_no += 1
            self.observation = None
        self.receipts[base["round"]] = (_decision_digest(req), receipt)
        return receipt

    def handle(self, req):
        if not isinstance(req, dict):
            return dict(status="rejected", reason="request must be an object")
        try:
            op, round_no = req.get("op"), req.get("round")
            if op == "submit" and type(round_no) is int and round_no in self.receipts:
                digest, reply = self.receipts[round_no]
                if _decision_digest(req) != digest:
                    return dict(status="rejected", reason="conflicting decision for a committed round")
                return reply
            if self.result["status"] != "running":
                return self._public_status()
            if op == "observe":
                return self._observe()
            if op == "close":
                self.result.update(status="invalid", failed_round=self.round_no,
                                   reason="closed before all operating decisions were submitted")
                self._persist()
                return self._public_status()
            if type(round_no) is not int or round_no != self.round_no:
                return dict(status="rejected", reason="request does not match the current round")
            if op == "submit":
                return self._submit(req)
            if op == "fail" and req.get("kind") in ("invalid", "infrastructure_error"):
                reason = req.get("reason")
                if not isinstance(reason, str) or not reason.strip():
                    return dict(status="rejected", reason="failure reason is required")
                if req["kind"] == "infrastructure_error":
                    self._infrastructure_error(RuntimeError(reason))
                else:
                    self.result.update(status="invalid", failed_round=self.round_no, reason=reason)
                    self._persist()
                return self._public_status()
            return dict(status="rejected", reason="unknown operation")
        except Exception as exc:
            self._infrastructure_error(exc)
            return self._public_status()


def _verify_completed(state, result, replay_dir, task):
    observations, actions, decisions = (_rows(state / name) for name in EVIDENCE)
    if any(len(rows) != task.ROUNDS for rows in (observations, actions, decisions)):
        raise RuntimeError("market does not have complete evidence for each operating round")
    for round_no, (view, action, choice) in enumerate(zip(observations, actions, decisions), 1):
        digest = _hash(view["observation"])
        if not all(row["round"] == round_no and row["observation_sha256"] == digest
                   for row in (view, action, choice)):
            raise RuntimeError(f"inconsistent observation or decision at round {round_no}")
        if choice["action_sha256"] != _hash(action["action"]) or _kind(choice["decision"]) != result["decision_kind"]:
            raise RuntimeError(f"inconsistent action or decision provenance at round {round_no}")
    replay = grade(None, result["seed"], replay_dir, version=result["world_version"],
                   replay=state / "actions.jsonl", task=task)
    if replay.get("status") != "ok" or replay.get("completed_rounds") != task.ROUNDS:
        raise RuntimeError("incomplete market replay")
    audit, reproduced = state / JUDGE_RECORDS, replay_dir / JUDGE_RECORDS
    if (audit.exists() != reproduced.exists()
            or (audit.exists() and audit.read_bytes() != reproduced.read_bytes())):
        raise RuntimeError("replay disagrees with the private market audit")
    # Compare the full task-defined accounting payload, including its complete key set.
    for key in ("seed", "world_version", "definition_hash", "completed_rounds", "operating_rounds",
                "clearing_rounds", "operating_gain_fen", "settlement"):
        if key not in result or key not in replay or encode(result[key]) != encode(replay[key]):
            raise RuntimeError(f"replay disagrees with live settlement: {key}")


def verify(output, state_dir=STATE_DIR, *, task=None):
    """Publish evidence, then reward last. A verifier fault must have no numeric reward."""
    state, out = Path(state_dir), Path(output)
    _private(out, create=True)
    snapshot = None
    for name in ("reward.txt", "reward.json"):
        (out / name).unlink(missing_ok=True)
    try:
        _private(state)
        snapshot = out / "live-evidence"
        try:
            snapshot.mkdir(mode=0o700)
        except FileExistsError:
            snapshot = Path(tempfile.mkdtemp(prefix="live-evidence-", dir=out))
        for name in (*EVIDENCE, JUDGE_RECORDS, "result.json", "error.json"):
            source = state / name
            try:
                info = source.lstat()
            except FileNotFoundError:
                continue  # Startup and storage failures may leave an incomplete journal.
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o022):
                raise RuntimeError(f"unexpected file in the trusted market journal: {name}")
            with source.open("rb") as src, (snapshot / name).open("xb") as dst:
                shutil.copyfileobj(src, dst)
                dst.flush()
                os.fsync(dst.fileno())
        if (snapshot / "error.json").exists():
            raise RuntimeError("the live service recorded an infrastructure error")
        task = load_task() if task is None else task
        result = _load(snapshot / "result.json")
        if result["status"] == "ok":
            with tempfile.TemporaryDirectory(dir=out) as temporary:
                _verify_completed(snapshot, result, Path(temporary) / "replay", task)
            reward = mean_yuan(result["operating_gain_fen"], 1)
        elif result["status"] == "invalid":
            if result["completed_rounds"] >= task.ROUNDS or not result.get("reason"):
                raise RuntimeError("inconsistent invalid market state")
            reward = INVALID_REWARD
        else:
            raise RuntimeError("market has no trustworthy terminal result")
        for name in EVIDENCE:
            target = out / name
            target.unlink(missing_ok=True)
            shutil.copyfile(snapshot / name, target)
        result["live_evidence_dir"] = snapshot.name
        result["reward_yuan"] = reward
        _save(out / "result.json", result)
        _publish(out / "reward.txt", reward + "\n")
        return result
    except Exception as exc:
        _save(out / "result.json", dict(status="verifier_error", reason=str(exc), reward_yuan=None,
                                       live_evidence_dir=snapshot.name if snapshot is not None else None))
        raise


def serve(state_dir=STATE_DIR, *, public_dir=PUBLIC_DIR, config_dir=INSTALL_DIR, task=None):
    state = Path(state_dir)
    _private(state, create=True)
    with (state / "service.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # The lock rejects a live daemon. The journal separately prevents starting
        # over after a daemon exit, even if an old socket is no longer listening.
        if any((state / name).exists() for name in (*EVIDENCE, "result.json", "error.json")):
            raise RuntimeError("refusing to reset a previously started market")
        try:
            seed = int((config_dir / "seed.txt").read_text().strip())
            version = (config_dir / "version.txt").read_text().strip()
            market = LiveMarket(state, seed, version, public_dir=public_dir, task=task)
            _listen(state / "control.sock", market)
        except Exception as exc:
            if not (state / "error.json").exists():
                _save(state / "error.json", dict(status="infrastructure_error", reason=str(exc)))
            raise


def _listen(endpoint, market):
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(endpoint))
        endpoint.chmod(0o600)
        listener.listen()
        while True:
            client, _ = listener.accept()
            with client, client.makefile("rb") as stream:
                try:
                    line = stream.readline(MAX_REQUEST + 1)
                    if len(line) > MAX_REQUEST or not line.endswith(b"\n"):
                        raise ValueError("incomplete or oversized control request")
                    request = json.loads(line)
                    encode(request)  # Reject non-finite numbers before touching the session.
                except (ValueError, UnicodeError, RecursionError):
                    reply = dict(status="rejected", reason="invalid request encoding")
                except ConnectionResetError:
                    continue
                else:
                    reply = market.handle(request)
                try:
                    client.sendall((encode(reply) + "\n").encode("utf-8"))
                except (BrokenPipeError, ConnectionResetError):
                    pass  # A retry returns the same committed receipt.


def send_request(raw, state_dir=STATE_DIR):
    state = Path(state_dir)
    _private(state)
    with socket.socket(socket.AF_UNIX) as client:
        client.connect(str(state / "control.sock"))
        client.sendall(raw.encode("utf-8") + b"\n")
        with client.makefile("rb") as stream:
            line = stream.readline(MAX_RESPONSE + 1)
        if len(line) > MAX_RESPONSE or not line.endswith(b"\n"):
            raise RuntimeError("missing or oversized market response")
        return json.loads(line)


def main():
    if os.geteuid() != 0 or sys.platform != "linux":
        raise RuntimeError("the market control entry requires the Linux root service account")
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="op", required=True)
    sub.add_parser("serve")
    sub.add_parser("request").add_argument("json", help="JSON request, or - for standard input")
    sub.add_parser("verify").add_argument("output", type=Path)
    args = parser.parse_args()
    if args.op == "serve":
        serve()
    elif args.op == "request":
        raw = sys.stdin.readline(MAX_REQUEST + 1).rstrip("\n") if args.json == "-" else args.json
        print(encode(send_request(raw)))
    else:
        print(encode(verify(args.output)))


if __name__ == "__main__":
    main()
