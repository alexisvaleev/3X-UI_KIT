"""Run the actual maintenance functions with temporary paths and stub services."""
import hashlib
import io
from pathlib import Path
import re
import sqlite3
import subprocess
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
KIT = (ROOT / "scripts/kit.sh").read_text()
INSTALL = (ROOT / "scripts/3x-ui.sh").read_text()


def function(name, src=KIT):
    return re.search(r"^" + name + r"\(\) \{.*?^\}\n", src, re.M | re.S)[0]


class Care(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def shell(self, names, code, ok=True, src=KIT):
        funcs = "".join(function(n, src) for n in names.split())
        for path in ("/usr/local", "/usr/bin/x-ui", "/root/", "/etc/", "/run/", "/var/"):
            funcs = funcs.replace(path, str(self.root) + path)
        script = """set -euo pipefail
CARE_STATE=$PWD
systemctl() { echo "$*" >>events; }
sleep() { :; }
warn() { echo "$*" >&2; }
""" + funcs + code
        proc = subprocess.run(["bash", "-c", script], cwd=self.root, text=True,
                              capture_output=True, timeout=10)
        self.assertEqual(proc.returncode == 0, ok, proc.stdout + proc.stderr)
        return proc.stdout

    def archive(self, corrupt=False):
        db = self.root / "test.db"
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE inbounds(id INTEGER)")
        con.close()
        part = self.root / "auto-20261230.tar.gz.part"
        with tarfile.open(part, "w:gz") as tar:
            for name in ("etc/x-ui/install-result.env", "etc/kit/kit.env", "kit-backup.env", "etc/x-ui/x-ui.db"):
                data = db.read_bytes() if name.endswith(".db") and not corrupt else b"x"
                info = tarfile.TarInfo("./" + name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        return part

    def test_retention_and_permissions(self):
        part = self.archive()
        for day in range(20, 30):
            (self.root / f"auto-202612{day}.tar.gz").touch()
        manual = self.root / "manual.tar.gz"
        manual.touch()
        self.shell("care_verify", f'care_verify "{part}"')
        self.assertEqual(len(list(self.root.glob("auto-*.tar.gz"))), 7)
        self.assertTrue(manual.exists())
        self.assertEqual(part.with_suffix("").stat().st_mode & 0o777, 0o600)
        self.assertFalse(part.exists())

    def test_corruption_preserves_old_copy(self):
        part = self.archive(corrupt=True)
        old = part.with_suffix("")
        old.write_bytes(b"old")
        self.shell("care_verify", f'care_verify "{part}"', ok=False)
        self.assertEqual(old.read_bytes(), b"old")

    def test_restart_after_confirmation_and_cooldown(self):
        self.shell("care_alert care_service", """
care_healthy() { test -f healthy; }
care_service x-ui
test ! -e events
care_service x-ui
care_service x-ui
test -e x-ui.problem
touch healthy
care_service x-ui
test ! -e x-ui.problem
test ! -e x-ui.failed
""")
        self.assertEqual((self.root / "events").read_text().count("restart x-ui"), 1)

    def test_disabled_unit_and_invalid_nginx(self):
        self.shell("care_alert care_service", """
care_healthy() { return 1; }
systemctl() { echo "$*" >>events; [[ $2 != -q || $3 != x-ui ]]; }
nginx() { return 1; }
care_service nginx
care_service nginx
care_service x-ui
care_service x-ui
""")
        self.assertNotIn("restart", (self.root / "events").read_text())

    def test_alert_once_then_recovery(self):
        self.shell("care_alert", """
mkdir -p etc/kit
touch etc/kit/telegram.json
care_notify() { echo "$*" >>events; }
care_alert backup failed
care_alert backup failed
care_alert backup ok
care_alert backup ok
""")
        messages = (self.root / "events").read_text().splitlines()
        self.assertEqual(len(messages), 2)
        self.assertIn("Восстановлено", messages[1])

    def test_care_off_persists(self):
        self.shell("care_setup", """
mkdir -p etc/kit
touch etc/kit/care-off
routes_timer_on() { :; }
care_setup
test ! -e events
""")

    def test_hourly_daily_and_backup_gate(self):
        self.shell("care_run care_alert", """
mkdir -p run
date() { case "$1" in +%Y%m%d) echo 20261230;; *) echo 2026123002;; esac; }
timeout() { return 0; }
care_service() { :; }
care_certs() { echo cert >>events; }
care_backup() { echo backup >>events; test -f ready; }
care_panel() { echo panel >>events; }
(care_run)
test -e backup.problem
test ! -e panel
touch ready
rm hour
(care_run)
(care_run)
test ! -e backup.problem
""")
        self.assertEqual((self.root / "events").read_text().splitlines(),
                         ["cert", "backup", "cert", "backup", "panel"])

    def test_no_downgrade_and_manual_mode(self):
        self.shell("newer care_panel", """
mkdir -p etc/kit usr/local/{bin,x-ui}
touch etc/kit/care-panel
KIT_MANUAL=$PWD/etc/kit/manual-update
auto_enabled() { :; }
XUI_PIN=v3.13.0 XRAY_PIN=v26.12.22
xray_version() { echo v26.12.20; }
echo 'echo 3.14.0' >usr/local/x-ui/x-ui
echo 'echo updated >>events' >usr/local/bin/kit
chmod +x usr/local/x-ui/x-ui usr/local/bin/kit
care_panel
test ! -e events
echo 'echo 3.12.0' >usr/local/x-ui/x-ui
touch "$KIT_MANUAL"
care_panel
test ! -e events
rm "$KIT_MANUAL"
care_panel
test -e events
""")

    def test_failure_after_stop_runs_rollback(self):
        self.shell("panel_exit panel_rollback", """
mkdir -p etc/x-ui old/{usr-local-x-ui,etc-x-ui} usr/local/x-ui tmp
echo old >old/usr-local-x-ui/x-ui
echo snapshot >old/x-ui.db
touch etc/x-ui/x-ui.db-wal
echo live >old/etc-x-ui/x-ui.db
panel_healthy() { :; }
PANEL_TMP=tmp PANEL_ROLLBACK=old
trap panel_exit EXIT
false
""", ok=False)
        self.assertEqual((self.root / "etc/x-ui/x-ui.db").read_text().strip(), "snapshot")
        self.assertFalse((self.root / "etc/x-ui/x-ui.db-wal").exists())
        self.assertIn("start x-ui", (self.root / "events").read_text())
        panel = function("panel_update")
        self.assertLess(panel.index("trap panel_exit EXIT"), panel.index("systemctl stop x-ui"))
        self.assertGreater(panel.index('PANEL_ROLLBACK=""'), panel.rindex("deep_probe"))

    def test_expiring_custom_cert_never_reissued(self):
        self.shell("care_certs care_alert", """
mkdir -p root/cert/custom
touch root/cert/custom/fullchain.pem
openssl() { return 1; }
timeout() { echo forbidden >events; }
care_certs
test -e tls-custom.problem
test ! -e events
""")

    def test_ip_issuance_retries_are_bounded(self):
        self.shell("retry_ip_cert", """
mkdir -p root/.acme.sh var/log
touch root/.acme.sh/acme.sh
chmod +x root/.acme.sh/acme.sh
HOST=192.0.2.1
kit_nginx_on_80() { return 1; }
port_busy() { return 1; }
timeout() { echo attempt >>events; return 1; }
if retry_ip_cert; then exit 1; fi
""", src=INSTALL)
        self.assertEqual((self.root / "events").read_text().splitlines(), ["attempt"] * 2)

    def test_hashes_in_quick_start(self):
        for file in ("README.md", "manuals/3x-ui.md"):
            doc = (ROOT / file).read_text()
            for script in ("3x-ui.sh", "kit-cascade.sh"):
                data = (ROOT / "scripts" / script).read_bytes().replace(b"\r\n", b"\n")
                line = next(line for line in doc.splitlines() if f"/scripts/{script} " in line)
                self.assertIn(hashlib.sha256(data).hexdigest(), line)
                self.assertLess(line.index("sha256sum -c"), line.index('bash "$f"'))

    def test_verified_core_before_stop(self):
        import zipfile
        with zipfile.ZipFile(self.root / "source.zip", "w") as archive:
            archive.writestr("xray", b"test core")
        checksums = r"^declare -A XRAY_ZIP_SHA256=\(.*?^\)"
        self.assertEqual(re.search(checksums, KIT, re.S | re.M)[0],
                         re.search(checksums, INSTALL, re.S | re.M)[0])
        names = "xray_fetch_verified panel_stage_core"
        common = """
xray_zip_arch() { echo 64; }
declare -A XRAY_ZIP_SHA256
XRAY_MIRRORS=(https://example.invalid)
XRAY_PIN=v1
curl() { cp source.zip xray.zip; }
"""
        self.shell(names, common + "XRAY_ZIP_SHA256[64]=bad\npanel_stage_core .", ok=False)
        self.assertFalse((self.root / "xray.keep").exists())
        self.shell(names, common + "XRAY_ZIP_SHA256[64]=$(sha256sum source.zip | cut -d' ' -f1)\npanel_stage_core .")
        self.assertEqual((self.root / "xray.keep").read_bytes(), b"test core")
        panel = function("panel_update")
        self.assertLess(panel.index("panel_stage_core"), panel.index("systemctl stop x-ui"))

    def test_pending_tls_only_allows_incomplete_install(self):
        start = INSTALL.index("  local resume_tls=no")
        end = INSTALL.index("  # Панель удалили", start)
        guard = INSTALL[start:end].replace("/etc/", "etc/").replace("/usr/", "usr/")
        common = """
RESULT=existing XUI_ENV=credentials
mkdir -p etc/kit usr/local/x-ui
touch existing credentials usr/local/x-ui/x-ui
chmod +x usr/local/x-ui/x-ui
die() { exit 1; }
"""
        common += "resume() {\n" + guard + 'test "$resume_tls" = yes\n}\n'
        self.shell("", common + "resume", ok=False)
        self.shell("", common + "touch etc/kit/ip-pending\nresume")
        self.assertIn('if [[ -f $RESULT && $resume_tls == no ]]; then', INSTALL)

    def test_managed_renewal(self):
        self.shell("care_certs care_alert", """
mkdir -p root/cert/ip/.xui-ip-ssl/current
touch root/cert/ip/{fullchain.pem,.xui-ip-ssl/current/config,.xui-ip-ssl/renew-v1}
chmod +x root/cert/ip/.xui-ip-ssl/renew-v1
openssl() { test -f renewed; }
timeout() { [[ $2 == */renew-v1 ]] && touch renewed; }
care_certs
test -e renewed
test ! -e tls-ip.problem
""")

    def test_lock_blocks_concurrent_jobs(self):
        self.shell("care_run", """
mkdir -p run
exec 8>run/kit-update.lock
flock -n 8
care_service() { echo unexpected >events; }
care_run
test ! -e events
""")

    def test_install_status(self):
        start = INSTALL.index('  if [[ $bad == yes ]]; then', INSTALL.index('chk=$(/usr/local/bin/kit check --deep'))
        result = INSTALL[start:INSTALL.index('  echo "Проверка служб', start)]
        out = self.shell("", 'R="" G="" N="" B="" Y="" bad=yes\n' + result)
        self.assertNotIn("Сервер работает", out)
        self.assertIn("kit check --deep", out)
        self.assertIn('[[ $bad == no && $limited == no ]]', INSTALL)


if __name__ == "__main__":
    unittest.main()
