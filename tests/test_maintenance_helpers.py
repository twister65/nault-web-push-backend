"""Exercise maintenance helper policy without real systemd or downtime."""
import subprocess
import unittest
from pathlib import Path


COMMON = Path(__file__).resolve().parents[1] / "scripts" / "common.sh"


class MaintenanceHelperTests(unittest.TestCase):
    def shell(self, script):
        result = subprocess.run(
            ["bash", "-c", 'source "$1"; shift\n' + script, "test", str(COMMON)],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_restart_override_only_for_candidate(self):
        self.shell("""
drop=$(mktemp -d)
gate=$drop/gate.conf
trap 'rm -rf -- "$drop"' EXIT
systemctl() { :; }
enable_gate
if grep -q '^Restart=' "$gate"; then exit 99; fi
enable_gate 1
grep -Fxq 'Restart=no' "$gate"
remove_gate
[[ ! -e $gate ]]
""")

    def test_failed_or_inactive_candidate_fails_immediately(self):
        self.shell("""
s=fixture
for state in failed inactive; do
    systemctl() {
        [[ $1 == show ]] || exit 98
        printf '%s\\n' "$state"
    }
    python3() { exit 98; }
    sleep() { exit 98; }
    if health 1 1; then exit 99; fi
done
""")

    def test_active_candidate_retries_health(self):
        self.shell("""
s=fixture
port=7085
calls=0
systemctl() {
    case "$1" in
        show) echo active;;
        is-active) return 0;;
        *) exit 98;;
    esac
}
python3() {
    cat >/dev/null
    calls=$((calls+1))
    [[ $calls == 3 ]]
}
sleep() { :; }
health 1 1
[[ $calls == 3 ]]
""")

    def test_normal_health_keeps_retry_policy(self):
        self.shell("""
s=fixture
port=7085
calls=0
systemctl() {
    [[ $1 == is-active ]] || exit 98
    calls=$((calls+1))
    [[ $calls == 3 ]]
}
python3() { cat >/dev/null; }
sleep() { :; }
health 0
[[ $calls == 3 ]]
""")
