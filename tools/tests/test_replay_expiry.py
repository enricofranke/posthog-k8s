"""Run the chart's startup logic with a file-backed stand-in for weed shell."""
import json
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "charts/posthog/files/seaweedfs/replay-expiry.sh"

# Like weed shell, report success even when a write did not stick. Print one
# field per line, as fs.configure in the pinned SeaweedFS image does.
WEED = """
import json
from pathlib import Path

config = Path("locations.json")
locations = json.loads(config.read_text()) if config.exists() else {}
_, *args = input().split()
if args and not Path("ignore-writes").exists():
    prefix, ttl, apply = args
    locations[prefix.split("=")[1]] = ttl.split("=")[1]
    config.write_text(json.dumps(locations))
print(json.dumps({"locations": [{"locationPrefix": k, "ttl": v} for k, v in locations.items()]}, indent=2))
"""


def start(tmp_path, bucket, *, check=True):
    (tmp_path / "weed.py").write_text(WEED)
    script = 'weed_shell() { python3 weed.py; }\nreplay_bucket=$1\n' + SCRIPT.read_text().replace("/data/", "./")
    return subprocess.run(["sh", "-ec", script, "sh", bucket], cwd=tmp_path, check=check, text=True, capture_output=True)


def test_enable_restart_move_and_disable(tmp_path):
    config = tmp_path / "locations.json"
    periods = {"30d": "30d", "90d": "90d", "6m": "6M", "1y": "1y", "5y": "5y"}
    rules = {f"/buckets/replays/session_recordings/{period}/": ttl for period, ttl in periods.items()}
    manual = "/buckets/replays/session_recordings/30d/"
    config.write_text(json.dumps({manual: "30d"}))
    start(tmp_path, "")
    assert json.loads(config.read_text()) == {manual: "30d"}
    start(tmp_path, "replays")
    start(tmp_path, "replays")
    assert json.loads(config.read_text()) == rules
    start(tmp_path, "new")
    disabled = {key: "0m" for key in rules} | {manual: "30d"}
    moved = {k.replace("/replays/", "/new/"): v for k, v in rules.items()}
    assert json.loads(config.read_text()) == disabled | moved
    start(tmp_path, "")
    assert json.loads(config.read_text()) == disabled | dict.fromkeys(moved, "0m")


def test_fail_on_conflicting_ttl_or_lost_write(tmp_path):
    config = tmp_path / "locations.json"
    prefix = "/buckets/replays/session_recordings/30d/"
    config.write_text(json.dumps({prefix: "2y"}))
    assert "existing TTL 2y conflicts" in start(tmp_path, "replays", check=False).stderr
    assert json.loads(config.read_text()) == {prefix: "2y"}
    config.write_text(json.dumps({prefix: "0m"}))
    (tmp_path / "ignore-writes").touch()
    result = start(tmp_path, "replays", check=False)
    assert result.returncode != 0
    assert f"could not set the TTL of {prefix} to 30d" in result.stderr
