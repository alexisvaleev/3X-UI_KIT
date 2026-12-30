"""Проверки self-steal своего домена в kit.sh и выпуска ec-384 в установщике.
python3 tools/test/kit_selfsteal_test.py"""
import json, os, re, subprocess, tempfile, unittest

root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
src = open(os.path.join(root, "scripts", "kit.sh"), encoding="utf-8").read()
installer = open(os.path.join(root, "scripts", "3x-ui.sh"), encoding="utf-8").read()


def shell_func(name, text=src):
    return re.search(r"^%s\(\) \{.*?^\}\n" % re.escape(name), text, re.S | re.M).group(0)


def bash(script, env=None):
    # Длинные функции с heredoc через bash -c на Windows обрезаются/каверзно перекодируются,
    # поэтому прогоняем их из файла (на Linux это тот же bash, просто надёжнее).
    fd, path = tempfile.mkstemp(suffix=".sh")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            # Windows jq.exe завершает строки CRLF; в production на Linux это не происходит.
            # Убираем CR в обёртке, иначе последнее поле @tsv не проходит даже корректную проверку regex.
            f.write('set -o pipefail\njq() { command jq "$@" | tr -d \'\\r\'; }\n' + script)
        return subprocess.run(["bash", path], capture_output=True, text=True, encoding="utf-8", env=env)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


INBOUND = [{
    "id": 1, "remark": "REALITY", "enable": True, "listen": "127.0.0.1", "port": 10443,
    "protocol": "vless", "expiryTime": 0, "total": 0,
    "settings": {"clients": [], "decryption": "none", "fallbacks": []},
    "streamSettings": {"network": "tcp", "security": "reality",
                       "realitySettings": {"target": "old.example:443", "serverNames": ["old.example"]}},
    "sniffing": {"enabled": False},
}]


class SniBody(unittest.TestCase):
    def body(self, args):
        d = tempfile.mkdtemp()
        lf = os.path.join(d, "list.json")
        with open(lf, "w", encoding="utf-8") as f:
            json.dump(INBOUND, f)
        script = 'inbounds_list() { cat "$LIST"; }\n' + shell_func("sni_body") + "\n" + args
        r = bash(script, dict(os.environ, LIST=lf))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        obj = json.loads(r.stdout.strip())
        return json.loads(obj["streamSettings"])

    def test_explicit_selfsteal_target(self):
        st = self.body("sni_body 1 reality vpn.example '[]' 127.0.0.1:10447")
        self.assertEqual(st["realitySettings"]["target"], "127.0.0.1:10447")
        self.assertEqual(st["realitySettings"]["serverNames"], ["vpn.example"])

    def test_default_target_unchanged(self):
        st = self.body("sni_body 1 reality vpn.example '[]'")
        self.assertEqual(st["realitySettings"]["target"], "vpn.example:443")


class PointsHere(unittest.TestCase):
    def probe(self, target):
        script = "set -u\nHOST=203.0.113.10\n" \
            + 'dns_a() { [[ $1 == own.example ]] && printf "%s\\n" 203.0.113.10; }\n' \
            + shell_func("host_ip") + shell_func("site_points_here") + shell_func("target_points_here") \
            + '\nif target_points_here "$TARGET"; then echo yes; else echo no; fi\n'
        r = bash(script, dict(os.environ, TARGET=target))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        return r.stdout.strip()

    def test_ip_and_domain_point_here(self):
        self.assertEqual(self.probe("203.0.113.10:443"), "yes")
        self.assertEqual(self.probe("own.example:443"), "yes")

    def test_localhost_and_other_do_not(self):
        self.assertEqual(self.probe("127.0.0.1:10447"), "no")
        self.assertEqual(self.probe("203.0.113.10:8443"), "no")
        self.assertEqual(self.probe("other.example:443"), "no")
        self.assertEqual(self.probe(""), "no")


class RotationPlan(unittest.TestCase):
    def rotate(self, args, single="yes", reverse=False, selfrow=False, dnsfail=False, localtarget=False):
        script = r'''
SNI_RE='^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$'
SNI_BRAND_RE='^$'
SNI_POOL=(foreign1.example foreign2.example)
SELFWEB_PORT=10447
SELFWEB_TARGET=127.0.0.1:10447
SINGLE=''' + single + r'''
B=; N=; G=; Y=; R=; D=
die() { echo "DIE: $*" >&2; exit 1; }
say() { echo "SAY: $*"; }
warn() { echo "WARN: $*" >&2; }
spin_start() { :; }; spin_stop() { :; }
sni_targets() { printf '1\treality\tREALITY\tvpn.example\n2\tmtproto\tMTProto\tmt.example\n3\treality\tXHTTP\tx.example\n'; }
inbounds_list() { cat <<'JSON'
[{"id":1,"protocol":"vless","listen":"127.0.0.1","streamSettings":{"network":"tcp","realitySettings":{"target":"vpn.example:443"}}},{"id":2,"protocol":"vless","listen":"127.0.0.1","streamSettings":{}},{"id":3,"protocol":"vless","listen":"127.0.0.1","streamSettings":{"network":"xhttp","realitySettings":{"target":"x.example:443"}}}]
JSON
}
grace_rows() { :; }
same_net() { return 1; }
sni_alive() { return 0; }
nearby_sites() { :; }
site_points_here() { [[ $1 == vpn.example ]]; }
target_points_here() { [[ $1 == vpn.example:443 ]]; }
''' + shell_func("sni_rotate") + "\nsni_rotate " + args + "\n"
        if selfrow:
            script = script.replace("printf '1\\treality\\tREALITY\\tvpn.example", "printf '1\\tself\\tREALITY\\tvpn.example", 1)
        if dnsfail:
            script = script.replace("site_points_here() { [[ $1 == vpn.example ]]; }", "site_points_here() { return 1; }", 1)
        if localtarget:
            script = script.replace('"target":"vpn.example:443"', '"target":"127.0.0.1:10447"', 1)
        if reverse:
            script = script.replace(
                "printf '1\\treality\\tREALITY\\tvpn.example\\n2\\tmtproto\\tMTProto\\tmt.example\\n3\\treality\\tXHTTP\\tx.example\\n'",
                "printf '3\\treality\\tXHTTP\\tx.example\\n1\\treality\\tREALITY\\tvpn.example\\n2\\tmtproto\\tMTProto\\tmt.example\\n'", 1)
        return bash(script)

    def test_own_domain_is_planned_as_selfsteal(self):
        r = self.rotate("--dry-run vpn.example")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("vpn.example  (свой домен, self-steal)", r.stdout)

    def test_main_reality_wins_over_xhttp_order(self):
        r = self.rotate("--dry-run vpn.example", reverse=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertRegex(r.stdout, r"REALITY\s+vpn\.example\s+→ vpn\.example\s+\(свой домен, self-steal\)")
        self.assertNotRegex(r.stdout, r"XHTTP\s+x\.example\s+→ vpn\.example")

    def test_own_domain_rejected_without_single_port(self):
        r = self.rotate("--dry-run vpn.example", single="no")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("петля REALITY", r.stderr)

    def test_same_own_domain_can_be_repeated_for_repair(self):
        r = self.rotate("--dry-run vpn.example", selfrow=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("vpn.example  (свой домен, self-steal)", r.stdout)

    def test_existing_selfsteal_stays_self_when_dns_fails(self):
        r = self.rotate("--dry-run vpn.example", selfrow=True, dnsfail=True, localtarget=True)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("vpn.example  (свой домен, self-steal)", r.stdout)


class NginxBlockParse(unittest.TestCase):
    def parse(self, text):
        d = tempfile.mkdtemp()
        cf = os.path.join(d, "kit.conf")
        with open(cf, "w", encoding="utf-8") as f:
            f.write(text)
        script = shell_func("selfsteal_domain_in_nginx") + '\nselfsteal_domain_in_nginx "$CONF"\n'
        r = bash(script, dict(os.environ, CONF=cf))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        return r.stdout.strip()

    def test_finds_selfsteal_domain(self):
        got = self.parse("""server {
    listen 127.0.0.1:10446 ssl;
    server_name _;
}
server {
    listen 127.0.0.1:10447 ssl;
    server_name vpn.example;
    location / {
        root /var/www/kit;
        index index.html;
    }
}
""")
        self.assertEqual(got, "vpn.example")

    def test_ignores_other_ports(self):
        got = self.parse("""server {
    listen 127.0.0.1:10446 ssl;
    server_name vpn.example;
}
""")
        self.assertEqual(got, "")


class GraceCleanup(unittest.TestCase):
    def test_expired_name_is_removed_from_servernames(self):
        for target in ("new.example:443", "127.0.0.1:10447"):
            with self.subTest(target=target):
                self.check_expiry(target)

    def check_expiry(self, target):
        d = tempfile.mkdtemp()
        lf = os.path.join(d, "list.json")
        gf = os.path.join(d, "grace.tsv")
        cap = os.path.join(d, "api.json")
        row = dict(INBOUND[0])
        row["streamSettings"] = json.loads(json.dumps(row["streamSettings"]))
        row["streamSettings"]["realitySettings"]["serverNames"] = ["new.example", "old.example"]
        row["streamSettings"]["realitySettings"]["target"] = target
        with open(lf, "w", encoding="utf-8") as f:
            json.dump([row], f)
        with open(gf, "w", encoding="utf-8") as f:
            json.dump([{"name": "old.example", "inbound_id": 1, "until": 1}], f)
        script = r'''
SNI_RE='^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$'
SNI_GRACE_MAX=2
SINGLE=no
die() { echo "DIE: $*" >&2; exit 1; }
say() { echo "SAY: $*"; }
warn() { echo "WARN: $*" >&2; }
inbounds_list() { cat "$LIST"; }
inbounds_down() { :; }
inbound_body_of() { printf '%s' "$1"; }
xray_heal() { :; }
grace_save() { cat >/dev/null; }
api() { printf '%s' "$3" >"$APICAP"; }
''' + shell_func("grace_rows") + shell_func("grace_merge") + shell_func("grace_json") \
            + shell_func("grace_gone") + shell_func("sni_targets") + shell_func("inbound_patch") \
            + shell_func("grace_cleanup") + '\ngrace_cleanup\n'
        r = bash(script, dict(os.environ, LIST=lf, SNI_GRACE=gf, APICAP=cap))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        with open(cap, encoding="utf-8") as f:
            body = json.load(f)
        st = body["streamSettings"]
        if isinstance(st, str):
            st = json.loads(st)
        self.assertEqual(st["realitySettings"]["serverNames"], ["new.example"])
        self.assertEqual(st["realitySettings"]["target"], target)


class RoutesSync(unittest.TestCase):
    MAP = """stream {
    map $ssl_preread_server_name $kit_upstream {
        old.example 127.0.0.1:10443;
        default 127.0.0.1:10446;
    }
}
"""

    def sync(self, inbounds, failed=False, source='cat "$LIST"'):
        d = tempfile.mkdtemp()
        cf = os.path.join(d, "kit-stream.conf")
        lf = os.path.join(d, "list.json")
        with open(cf, "w", encoding="utf-8") as f:
            f.write(self.MAP)
        with open(lf, "w", encoding="utf-8") as f:
            f.write(inbounds)
        script = r'''
SNI_RE='^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$'
die() { echo "DIE: $*" >&2; exit 1; }
say() { echo "SAY: $*"; }
routes_timer_on() { :; }
inbounds_list() { cat "$LIST"; }
nginx() { return 0; }
systemctl() { return 0; }
''' + shell_func("route_rows") + shell_func("routes_sync") + '\nroutes_sync --quiet\n'
        script = script.replace('inbounds_list() { cat "$LIST"; }', 'inbounds_list() { ' + source + '; }')
        r = bash("set -Eeuo pipefail\n" + script, dict(os.environ, LIST=lf, ROUTES_CONF=cf))
        self.assertEqual(r.returncode != 0, failed, r.stderr + r.stdout)
        with open(cf, encoding="utf-8") as f:
            return f.read()

    def test_empty_enabled_inbounds_clear_stale_names(self):
        got = self.sync("[]")
        self.assertNotIn("old.example", got)
        self.assertIn("default 127.0.0.1:10446;", got)

    def test_bad_snapshot_never_replaces_map(self):
        for data in ("", "null", "{}", "[", "[]\n[]", json.dumps(INBOUND + [dict(INBOUND[0], streamSettings="{")]),
                     json.dumps([dict(INBOUND[0], port=0)]), json.dumps([dict(INBOUND[0], streamSettings={})])):
            with self.subTest(data=data):
                self.assertEqual(self.sync(data, failed=True), self.MAP)
        self.assertEqual(self.sync("[]", failed=True, source='cat "$LIST"; return 1'), self.MAP)

    def test_enabled_and_disabled_routes(self):
        row = dict(INBOUND[0], streamSettings=json.dumps(INBOUND[0]["streamSettings"]))
        self.assertEqual(self.sync(json.dumps([row])), self.MAP)
        self.assertNotIn("old.example", self.sync(json.dumps([dict(row, enable=False)])))


class FailureHandling(unittest.TestCase):
    def test_failed_nginx_dump_does_not_abort_checks(self):
        script = r'''
set -Eeuo pipefail
SINGLE=yes
systemctl() { return 0; }
nginx() { return 1; }
c_ok() { :; }
c_bad() { :; }
c_info() { :; }
auto_enabled() { return 0; }
limit_timer_enabled() { return 0; }
inbounds_list() { echo '[]'; }
''' + shell_func("check_services") + '\ncheck_services\necho done\n'
        r = bash(script)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("done", r.stdout)

    def test_ufw_rollback_only_for_new_rule(self):
        script = r'''
set -Eeuo pipefail
self_cert_valid() { return 1; }
install() { :; }
kit_nginx_listens() { return 0; }
install_self_cert() { return "$CERT_RC"; }
ufw() {
  if [[ $1 == status ]]; then printf 'Status: active\n%s\n' "$PRIOR"; else echo "$*" >&3; fi
}
exec 3>&1
''' + shell_func("issue_self_cert").replace("/root/.acme.sh/acme.sh", "/bin/true") + '\nissue_self_cert vpn.example\n'
        for prior, rc, calls in (("", 1, ["allow 80/tcp", "delete allow 80/tcp"]),
                                 ("80/tcp ALLOW Anywhere", 1, []), ("80/tcp DENY Anywhere", 1, []),
                                 ("", 0, ["allow 80/tcp"])):
            with self.subTest(prior=prior, rc=rc):
                r = bash(script, dict(os.environ, PRIOR=prior, CERT_RC=str(rc)))
                self.assertEqual(r.returncode, rc, r.stderr)
                self.assertEqual(r.stdout.splitlines(), calls)

    def test_xhttp_requires_distinct_name(self):
        script = 'die() { exit 1; }\n' + shell_func("check_xhttp_sni", installer)
        for name, rc in (("", 1), ("VPN.example", 1), ("other.example", 0)):
            r = bash(script + 'check_xhttp_sni vpn.example "' + name + '"\n')
            self.assertEqual(r.returncode, rc, r.stderr)


class NginxBlockRemove(unittest.TestCase):
    def test_removes_only_selfsteal_block(self):
        text = """server {
    listen 127.0.0.1:10446 ssl;
    server_name _;
}
server {
    listen 127.0.0.1:10447 ssl;
    server_name vpn.example;
    location / {
        root /var/www/kit;
    }
}
server {
    listen 8443 ssl;
    server_name _;
}
"""
        d = tempfile.mkdtemp()
        cf = os.path.join(d, "kit.conf")
        with open(cf, "w", encoding="utf-8") as f:
            f.write(text)
        script = 'nginx() { return 0; }\nsystemctl() { return 0; }\n' \
            + shell_func("selfsteal_remove_nginx") + '\nselfsteal_remove_nginx vpn.example\n'
        r = bash(script, dict(os.environ, PANEL_CONF=cf))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        with open(cf, encoding="utf-8") as f:
            got = f.read()
        self.assertNotIn("10447", got)
        self.assertIn("10446", got)
        self.assertIn("8443", got)


class StaticRegressions(unittest.TestCase):
    def test_installer_uses_ec384(self):
        self.assertIn("--keylength ec-384", installer)
        self.assertNotIn("--keylength ec-256", installer)

    def test_installer_rejects_own_domain_as_foreign_sni(self):
        self.assertIn("domain_points_here_q", installer)
        self.assertIn("используйте --domain", installer)

    def test_check_is_read_only(self):
        body = shell_func("cmd_check")
        self.assertNotIn("grace_cleanup", body)
        self.assertIn("ничего не меняет", body)

    def test_check_detects_reality_loop(self):
        body = shell_func("check_masking")
        self.assertIn("target_points_here", body)
        self.assertLess(body.index("target_points_here"), body.index("sni_alive"))

    def test_disabled_inbounds_are_not_counted(self):
        self.assertIn('select(.listen == "127.0.0.1" and .enable == true)', shell_func("route_rows"))
        self.assertIn('select(.protocol == "vless" and .enable == true)', shell_func("check_masking"))
        self.assertIn('[.[] | select(.enable == true)] | length', shell_func("check_routes"))

    def test_rotation_prepares_selfsteal(self):
        body = shell_func("sni_rotate")
        self.assertIn("SELFWEB_TARGET", body)
        self.assertIn("selfsteal_prepare", body)
        self.assertLess(body.index('issue_self_cert "$selfdomain"'), body.index("local -a done_i=()"))
        self.assertLess(body.index("xray_restart_core"), body.index('selfsteal_prepare "$selfdomain"'))
        self.assertLess(body.index("selfsteal_prepare"), body.index("local conf=/etc/nginx/kit-stream.conf"))
        self.assertIn("selfsteal_remove_nginx", body)


if __name__ == "__main__":
    unittest.main()
