"""Проверка ответов kit-sub и запросов отдельных ссылок без установленной панели."""
import base64
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
KIT = (SCRIPTS / "kit.sh").read_text(encoding="utf-8")
INSTALL = (SCRIPTS / "3x-ui.sh").read_text(encoding="utf-8")


def function(name, source=KIT):
    return re.search(r"^" + name + r"\(\) \{.*?^\}\n", source, re.M | re.S)[0]


CHECK = function("sub_body_ok").split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
SERVER = {"address": "test.invalid", "port": 443, "id": "secret"}
VLESS = {"protocol": "vless", "settings": SERVER}
LINK = b"vless://secret@test.invalid:443?security=reality\n"


class Subscription(unittest.TestCase):
    def check(self, body, ok, ua="v2rayN/7.0"):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "body"
            path.write_bytes(body)
            p = subprocess.run([sys.executable, "-X", "utf8", "-c", CHECK, str(path), ua],
                               capture_output=True, timeout=10)
        self.assertEqual(p.stderr, b"")
        self.assertEqual(p.returncode, 0 if ok else 1, p.stdout)
        self.assertTrue(p.stdout.strip())
        self.assertNotIn(b"secret", p.stdout)
        self.assertNotIn(b"test.invalid", p.stdout)
        return p.stdout

    def test_xray_without_uri(self):
        for data in ({"outbounds": [VLESS]}, [{"outbounds": [{"protocol": "freedom"}, VLESS]}],
                     {"outbounds": [{"protocol": "vless", "settings": {"vnext": [SERVER]}}]},
                     {"outbounds": [{"protocol": "trojan", "settings": {"servers": [SERVER]}}]}):
            body = json.dumps(data).encode()
            self.assertNotIn(b"://", body)
            self.assertIn(b"Xray JSON", self.check(body, True))

    def test_invalid_200(self):
        for body in (b"", b"[]", b"{bad", b'{"outbounds":[]}', b'{"error":"https://test.invalid"}',
                     b'{"outbounds":[{"protocol":"vless","settings":{}}]}',
                     b'{"dns":{"servers":["https://test.invalid"]},"outbounds":[{"protocol":"freedom"}]}',
                     b"<html>https://test.invalid</html>", b"https://test.invalid", b"vless://",
                     base64.b64encode(b"error"), b"invalid base64"):
            self.check(body, False)

    def test_links_and_clash(self):
        for ua in ("Happ/1.0", "HiddifyNext/2.0", "v2rayN/7.0"):
            self.check(LINK, True, ua)
            self.check(base64.encodebytes(LINK * 2048), True, ua)
        self.check(b"proxies:\n  - {name: test, type: vless}\n", True, "clash-verge/v2")
        self.check(LINK, False, "clash-verge/v2")


@unittest.skipIf(sys.platform == "win32", "Интеграция с Bash на Linux")
class Shell(unittest.TestCase):
    def test_check_subscription(self):
        funcs = function("sub_body_ok") + function("check_subscription").replace("/etc/kit-sub/config.json", "config.json")
        script = funcs + r"""
api() { echo '{}'; }
clients() { echo '[{"subId":"abc"}]'; }
c_ok() { echo "OK $*"; }
c_bad() { echo "BAD $*"; }
curl() {
  local ua file
  while (($# > 1)); do
    case $1 in -A) ua=$2 ;; -o) file=$2 ;; esac
    shift
  done
  case "$ua" in
    v2rayN/7.0)
      [[ $1 == http://127.0.0.1:2096/sub/abc ]] || return 1
      cat response >"$file" ;;
    clash*) echo 'proxies: [{type: vless}]' >"$file" ;;
    *) echo 'vless://secret@test.invalid:443' >"$file" ;;
  esac
  printf 200
}
SINGLE=yes
check_subscription
"""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "config.json").write_text('{"port":2096,"path":"/sub/"}')
            for body, errors in ((json.dumps([{"outbounds": [VLESS]}]), 0), ("[]", 1)):
                (Path(tmp) / "response").write_text(body)
                out = subprocess.check_output(["bash", "-Eeuo", "pipefail", "-c", script], cwd=tmp, text=True)
                self.assertEqual(out.count("BAD"), errors, out)
                self.assertEqual(out.count("OK"), 5 - errors, out)
                self.assertIn("v2rayN/7.0", out)
                self.assertIn("JSON", out)
                self.assertNotIn("secret", out)

    def test_internal_links_use_neutral_agent(self):
        script = function("sub_links", INSTALL) + function("collect_links") + r"""
HOST=test.invalid SUB_INTERNAL=2097 SUB_PORT=2096 SUB_PATH=/sub/ TRUSTED=yes
curl() {
  case "$*" in
    *v2rayN*) echo '{"outbounds":[]}' ;;
    *-awg) echo 'vpn://extra' ;;
    *) echo 'vless://user@test.invalid:443' | base64 ;;
  esac
}
sub_links abc 1
collect_links abc '^[a-z]+://'
"""
        out = subprocess.check_output(["bash", "-Eeuo", "pipefail", "-c", script], text=True)
        self.assertEqual(out.splitlines(), ["vless://user@test.invalid:443"] * 2 + ["vpn://extra"])

    def test_install_status_does_not_trigger_err(self):
        end = function("main", INSTALL).splitlines()[-2]
        for bad, limited, code in (("yes", "no", 1), ("no", "yes", 1), ("no", "no", 0)):
            script = f"trap 'echo ERR' ERR\nbad={bad} limited={limited}\nfinish() {{\n{end}\n}}\nfinish"
            p = subprocess.run(["bash", "-Eeuo", "pipefail", "-c", script], capture_output=True)
            self.assertEqual((p.returncode, p.stdout, p.stderr), (code, b"", b""))


if __name__ == "__main__":
    unittest.main()
