"""Trusted verifier entry point for the exported program or interactive episode."""
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import sys
import tempfile


def main():
    if os.geteuid() != 0:
        raise RuntimeError("use the root verifier service account")
    logs = Path("/logs/verifier")
    for directory in (logs.parent, logs):
        if not stat.S_ISDIR(directory.lstat().st_mode):
            raise RuntimeError(f"expected a verifier directory at {directory}")
    os.chown(logs, 0, 0)
    logs.chmod(0o700)
    batch = logs / "batch"
    if batch.exists():
        archived = Path(tempfile.mkdtemp(prefix="previous-publication-", dir=batch))
        for name in ("reward.txt", "reward.json", "result.json"):
            if (logs / name).exists():
                (logs / name).replace(archived / name)
        raise FileExistsError("batch evidence already exists; use a fresh trial")
    for name in ("reward.txt", "reward.json"):
        (logs / name).unlink(missing_ok=True)
    if (sys.platform != "linux" or platform.machine() not in ("aarch64", "x86_64")
            or sys.version_info[:3] != (3, 11, 15)):
        raise RuntimeError("expected Linux ARM64 or AMD64 and Python 3.11.15")
    install = Path("/opt/marketing-task")
    sys.path.insert(0, str(install))
    mode = (install / "mode.txt").read_text().strip()
    if mode == "interactive":
        from benchmarks.episode_live import verify
        verify(logs)
        return
    if mode != "program":
        raise RuntimeError("unknown trusted evaluation mode")
    from benchmarks.episode_runner import grade_batch
    (logs / "result.json").unlink(missing_ok=True)
    try:
        result = grade_batch(Path("/workspace/strategy.py"), json.loads((install / "seeds.json").read_text()),
                             batch, version=(install / "version.txt").read_text().strip())
    finally:
        if (batch / "result.json").is_file():
            shutil.copyfile(batch / "result.json", logs / "result.json")
    if result["status"] not in ("ok", "invalid") or result["completed_seeds"] != result["planned_seeds"]:
        raise RuntimeError("incomplete batch cannot publish a reward")
    pending = logs / "reward.tmp"
    pending.write_text(result["reward_yuan"] + "\n")
    pending.replace(logs / "reward.txt")


if __name__ == "__main__":
    main()
