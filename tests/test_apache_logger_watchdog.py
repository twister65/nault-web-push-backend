"""Isolated Bash watchdog tests: no systemd, root, network or Apache needed."""
import pathlib
import subprocess
import tempfile
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "scripts/apache-logger-watchdog.sh"

IDENTITY = r'''
systemctl() {
    case "$4" in
        MainPID) echo "$MAIN" ;;
        ControlGroup) echo "$GROUP" ;;
        *) return 2 ;;
    esac
}
native_pid() { echo 3456; }
apache_identity() { [[ "$1" == 3456 && "$2" == /system.slice/apache2.service && "$IDENTITY_OK" == yes ]]; }
pgrep() {
    case "$LOOKUP" in
        present) echo 3458 ;;
        absent) return 1 ;;
        *) return 2 ;;
    esac
}
filter_identity() { [[ "$1" == 3458 && "$2" == 3456 && "$3" == /system.slice/apache2.service && "$FILTER_OK" == yes ]]; }
MAIN=3456
GROUP=/system.slice/apache2.service
IDENTITY_OK=yes
LOOKUP=present
FILTER_OK=yes
'''

RECOVERY = r'''
STATE=$2
active_calls=0
observed=0
ACTIVE=active
DESTINATION=safe
OBSERVATIONS=(1 1 1 0)
CONFIG=good
RELOAD=good
STOP_AT=0
NOW=1000
apache_active() {
    active_calls=$((active_calls + 1))
    if [[ "$ACTIVE" == unknown ]]; then return 2; fi
    if [[ "$ACTIVE" == inactive || "$active_calls" == "$STOP_AT" ]]; then return 1; fi
    return 0
}
check_destination() {
    if [[ "$DESTINATION" != safe ]]; then error "unsafe logger destination"; return 2; fi
}
logger_present() {
    local rc
    rc=${OBSERVATIONS[$observed]:-1}
    observed=$((observed + 1))
    return "$rc"
}
uptime_seconds() { echo "$NOW"; }
sleep() { :; }
apache2ctl() {
    echo "CONFIGTEST"
    [[ "$CONFIG" == good ]]
}
systemctl() {
    [[ "$*" == "reload apache2.service" ]] || return 99
    echo "RELOAD"
    [[ "$RELOAD" == good ]]
}
'''

class WatchdogTests(unittest.TestCase):
    def shell(self, body, expected=0, prefix="", timestamp=None):
        with tempfile.TemporaryDirectory() as state:
            marker = pathlib.Path(state) / "last-attempt"
            if timestamp is not None:
                marker.write_text(timestamp + "\n")
            result = subprocess.run(
                ["bash", "-c",
                 'set -euo pipefail; source "$1"; ' + prefix + "\n" + body,
                 "watchdog-test", str(SCRIPT), state],
                capture_output=True, text=True, timeout=10,
            )
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, expected, output)
            return output, marker.read_text().strip() if marker.exists() else None

    def observe(self, settings="", expected=0):
        return self.shell(settings + "\nif logger_present; then exit 0; else exit $?; fi",
                          expected, IDENTITY)[0]

    def recover(self, settings="", expected=0, timestamp=None):
        return self.shell(settings + "\nwatchdog", expected, RECOVERY, timestamp)

    def test_bash_syntax(self):
        subprocess.run(["bash", "-n", str(SCRIPT)], check=True)

    def test_normal_identity(self):
        self.observe()

    def test_native_fallback_healthy(self):
        self.assertIn("Using native Apache PID: 3456", self.observe("MAIN=0"))

    def test_native_fallback_missing(self):
        self.observe("MAIN=0; LOOKUP=absent", expected=1)

    def test_mismatched_pid(self):
        self.assertIn("inconsistent Apache PID", self.observe("MAIN=1234", 2))

    def test_unknown_pid(self):
        self.observe("MAIN=''", 2)

    def test_invalid_group(self):
        self.observe("GROUP=/", 2)

    def test_stale_pid_or_wrong_process(self):
        self.observe("IDENTITY_OK=no", 2)

    def test_wrong_filter_identity(self):
        self.observe("FILTER_OK=no", 2)

    def test_lookup_error_is_not_absence(self):
        self.observe("LOOKUP=error", 2)

    def test_apache_identity_checks(self):
        body = r'''
ps() {
    case "$4" in
        euid=) echo " $UID_VALUE" ;;
        stat=) echo " $PROC_STATE" ;;
        *) return 2 ;;
    esac
}
readlink() { echo "$EXE"; }
grep() { [[ "$GROUP_OK" == yes && "$2" == "0::/system.slice/apache2.service" ]]; }
UID_VALUE=0
PROC_STATE=Ss
EXE=/usr/sbin/apache2
GROUP_OK=yes
apache_identity 3456 /system.slice/apache2.service
GROUP_OK=no
if apache_identity 3456 /system.slice/apache2.service; then exit 99; fi
GROUP_OK=yes
UID_VALUE=1000
if apache_identity 3456 /system.slice/apache2.service; then exit 99; fi
UID_VALUE=0
EXE=/usr/bin/other
if apache_identity 3456 /system.slice/apache2.service; then exit 99; fi
EXE=/usr/sbin/apache2
PROC_STATE=Z
if apache_identity 3456 /system.slice/apache2.service; then exit 99; fi
'''
        self.shell(body)

    def test_symlink_pidfile_rejected(self):
        self.shell('PIDFILE="$2/apache.pid"; touch "$2/real"; ln -s "$2/real" "$PIDFILE"; '
                   'if native_pid; then exit 99; else exit $?; fi', 2)

    def test_symlink_log_rejected(self):
        self.shell('LOGDIR="$2"; LOG="$2/log"; touch "$2/real"; ln -s "$2/real" "$LOG"; '
                   'if check_destination; then exit 99; else exit $?; fi', 2)

    def test_insecure_log_permissions_rejected(self):
        body = r'''
LOGDIR=$2
LOG="$2/log"
touch "$LOG"
stat() {
    if [[ "$3" == "$LOGDIR" ]]; then echo "750 root:adm"; else echo "644 root:adm 1"; fi
}
if check_destination; then exit 99; else exit $?; fi
'''
        self.shell(body, 2)

    def test_healthy_no_reload(self):
        out, marker = self.recover("OBSERVATIONS=(0)")
        self.assertIn("Logger healthy", out)
        self.assertNotIn("RELOAD", out)
        self.assertIsNone(marker)

    def test_inactive_no_reload(self):
        out, marker = self.recover("ACTIVE=inactive")
        self.assertIn("no action", out)
        self.assertNotIn("RELOAD", out)
        self.assertIsNone(marker)

    def test_unknown_apache_state(self):
        out, _ = self.recover("ACTIVE=unknown", 1)
        self.assertNotIn("RELOAD", out)

    def test_unsafe_destination_no_reload(self):
        out, _ = self.recover("DESTINATION=unsafe", 1)
        self.assertIn("unsafe logger destination", out)
        self.assertNotIn("RELOAD", out)

    def test_uncertain_identity_no_reload(self):
        out, _ = self.recover("OBSERVATIONS=(2)", 1)
        self.assertNotIn("RELOAD", out)

    def test_transient_absence_no_reload(self):
        out, marker = self.recover("OBSERVATIONS=(1 0)")
        self.assertIn("recovered without intervention", out)
        self.assertNotIn("RELOAD", out)
        self.assertIsNone(marker)

    def test_recovery(self):
        out, marker = self.recover()
        self.assertIn("CONFIGTEST", out)
        self.assertEqual(out.splitlines().count("RELOAD"), 1)
        self.assertIn("Logger process recovered successfully", out)
        self.assertEqual(marker, "1000")

    def test_cooldown(self):
        out, marker = self.recover(expected=1, timestamp="900")
        self.assertIn("cooldown active", out)
        self.assertNotIn("CONFIGTEST", out)
        self.assertNotIn("RELOAD", out)
        self.assertEqual(marker, "900")

    def test_cooldown_boundary(self):
        out, marker = self.recover(timestamp="700")
        self.assertIn("RELOAD", out)
        self.assertEqual(marker, "1000")

    def test_invalid_timestamp(self):
        out, marker = self.recover(expected=1, timestamp="invalid")
        self.assertNotIn("RELOAD", out)
        self.assertEqual(marker, "invalid")

    def test_config_error(self):
        out, marker = self.recover("CONFIG=bad", 1)
        self.assertIn("CONFIGTEST", out)
        self.assertNotIn("RELOAD", out)
        self.assertEqual(marker, "1000")

    def test_apache_stops_before_reload(self):
        out, _ = self.recover("STOP_AT=3")
        self.assertIn("no action", out)
        self.assertNotIn("RELOAD", out)

    def test_uncertainty_before_reload(self):
        out, _ = self.recover("OBSERVATIONS=(1 1 2)", 1)
        self.assertNotIn("RELOAD", out)

    def test_reload_error(self):
        out, _ = self.recover("RELOAD=bad", 1)
        self.assertEqual(out.splitlines().count("RELOAD"), 1)
        self.assertNotIn("recovered successfully", out)

    def test_recovery_failure(self):
        out, _ = self.recover("OBSERVATIONS=(1 1 1)", 1)
        self.assertEqual(out.splitlines().count("RELOAD"), 1)
        self.assertIn("logger recovery failed", out)


if __name__ == "__main__":
    unittest.main()
