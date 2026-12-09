"""Extrae check_baseline.py del Apéndice D de SKILL.md y lo corre contra repos de prueba.

La skill le pide al agente que copie ese script "tal cual": si el bloque deja de compilar o de detectar,
la skill entera falla en silencio. Run: python -m unittest discover tests
"""
import calendar
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def add_months(d: datetime.date, months: int) -> datetime.date:
    y, m = divmod(d.month - 1 + months, 12)
    y, m = d.year + y, m + 1
    return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1]))


def extract_script() -> str:
    text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    section = text.split("## Apéndice D", 1)[1]
    m = re.search(r"```python\n(.*?)\n```", section, re.S)
    assert m, "no hay bloque ```python en el Apéndice D"
    return m.group(1)


class TestCheckBaseline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.script = cls.tmp / "check_baseline.py"
        cls.script.write_text(extract_script(), encoding="utf-8")

    def run_check(self, repo: Path, *flags):
        r = subprocess.run([sys.executable, "-X", "utf8", str(self.script), str(repo), "--json", *flags],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertIn(r.returncode, (0, 1), r.stderr)
        return json.loads(r.stdout)

    def test_script_compiles(self):
        compile(self.script.read_text(encoding="utf-8"), "check_baseline.py", "exec")

    def test_empty_repo_reports_core_files_missing(self):
        repo = self.tmp / "empty"
        repo.mkdir()
        out = json.dumps(self.run_check(repo))
        for f in ("README.md", "ARCHITECTURE.md", "SECURITY.md", ".gitignore"):
            self.assertIn(f, out)

    @staticmethod
    def states(report):
        return {i["file"]: i["state"] for i in report["items"]}

    def test_states_change_from_missing_to_thin_to_complete(self):
        empty = self.tmp / "e"
        empty.mkdir()
        thin = self.tmp / "thin"
        thin.mkdir()
        (thin / "README.md").write_text("# x\n", encoding="utf-8")
        full = self.tmp / "full"
        full.mkdir()
        (full / "README.md").write_text("# Proyecto\n\n" + "Qué es, cómo se corre y cómo se despliega. " * 40, encoding="utf-8")
        (full / ".gitignore").write_text("node_modules/\n.env\n.env.*\n", encoding="utf-8")
        (full / ".gitattributes").write_text("* text=auto eol=lf\n", encoding="utf-8")
        s_empty, s_thin, s_full = (self.states(self.run_check(r)) for r in (empty, thin, full))
        self.assertNotEqual(s_empty["README.md"], s_thin["README.md"])
        self.assertEqual(s_thin["README.md"], "casi vacío")
        self.assertNotIn(s_full["README.md"], (s_empty["README.md"], "casi vacío"))
        self.assertNotEqual(s_full[".gitignore"], "incompleto")
        self.assertNotEqual(s_full[".gitattributes"], "incompleto")

    MIT = "MIT License\n\nCopyright (c) 2026 x\n\nPermission is hereby granted, free of charge, " * 3

    def test_open_source_repo_requires_community_files(self):
        repo = self.tmp / "oss"
        repo.mkdir()
        (repo / "LICENSE").write_text(self.MIT, encoding="utf-8")
        report = self.run_check(repo)
        s = self.states(report)
        self.assertTrue(report["assumed"]["public"])
        for f in ("CONTRIBUTING.md", "CODE_OF_CONDUCT.md", ".github/PULL_REQUEST_TEMPLATE.md",
                  ".github/ISSUE_TEMPLATE/"):
            self.assertEqual(s.get(f), "falta", (f, s))
        self.assertEqual(s.get(".editorconfig"), "falta")

    def test_private_repo_does_not_require_community_files(self):
        repo = self.tmp / "priv"
        repo.mkdir()
        s = self.states(self.run_check(repo, "--no-public"))
        for f in ("CONTRIBUTING.md", "CODE_OF_CONDUCT.md"):
            self.assertEqual(s.get(f), "no aplica", (f, s))
        self.assertEqual(s.get(".editorconfig"), "falta")

    def test_changelog_required_only_when_versioned(self):
        plain = self.tmp / "nover"
        plain.mkdir()
        versioned = self.tmp / "ver"
        versioned.mkdir()
        (versioned / "package.json").write_text(json.dumps({"name": "x", "version": "1.2.0"}), encoding="utf-8")
        self.assertEqual(self.states(self.run_check(plain, "--no-public")).get("CHANGELOG.md"), "no aplica")
        self.assertEqual(self.states(self.run_check(versioned, "--no-public")).get("CHANGELOG.md"), "falta")

    def test_roadmap_pending_until_north_defined(self):
        bare = self.tmp / "rm_bare"
        bare.mkdir()
        report = self.run_check(bare, "--no-public")
        self.assertEqual(self.states(report).get("ROADMAP.md"), "pendiente sin anotar")
        noted = self.tmp / "rm_noted"
        noted.mkdir()
        (noted / "README.md").write_text("# x\n\nRoadmap: pendiente, el norte no está definido.\n", encoding="utf-8")
        self.assertEqual(self.states(self.run_check(noted, "--no-public")).get("ROADMAP.md"), "pendiente anotado")
        # Pending (noted or not) never counts as missing: only the north being defined makes it required.
        defined = self.run_check(bare, "--no-public", "--roadmap-defined")
        self.assertEqual(defined["missing_count"], report["missing_count"] + 1)

    def test_roadmap_missing_when_north_defined(self):
        repo = self.tmp / "rm_def"
        repo.mkdir()
        self.assertEqual(self.states(self.run_check(repo, "--no-public", "--roadmap-defined")).get("ROADMAP.md"), "falta")
        (repo / "ROADMAP.md").write_text("# Roadmap\n\n## Norte\n" + "Qué es el producto terminado. " * 20, encoding="utf-8")
        self.assertEqual(self.states(self.run_check(repo, "--no-public", "--roadmap-defined")).get("ROADMAP.md"), "ok")
        self.assertEqual(self.states(self.run_check(repo, "--no-public")).get("ROADMAP.md"), "ok")

    def test_roadmap_note_links_staged_plan(self):
        repo = self.tmp / "rm_plan"
        (repo / "docs" / "specs" / "c1").mkdir(parents=True)
        (repo / "docs" / "specs" / "c1" / "plan.md").write_text("# Plan\n", encoding="utf-8")
        item = next(i for i in self.run_check(repo, "--no-public", "--roadmap-defined")["items"]
                    if i["file"] == "ROADMAP.md")
        self.assertIn("docs/specs/c1/plan.md", item["note"])

    def test_github_actions_checkout_is_not_a_payment_signal(self):
        repo = self.tmp / "ci"
        (repo / ".github" / "workflows").mkdir(parents=True)
        (repo / ".github" / "workflows" / "lint.yml").write_text(
            "jobs:\n  a:\n    steps:\n      - uses: actions/checkout@v4\n", encoding="utf-8")
        report = self.run_check(repo)
        self.assertNotIn("payments", report["signals"], report["signals"])
        self.assertFalse(report["assumed"]["sells_online"])

    def test_architecture_under_docs_counts(self):
        repo = self.tmp / "arch"
        (repo / "docs").mkdir(parents=True)
        (repo / "docs" / "ARCHITECTURE.md").write_text("# Arquitectura\n\n" + "Componentes y flujo. " * 30, encoding="utf-8")
        s = self.states(self.run_check(repo))
        self.assertEqual(s["ARCHITECTURE.md"], "ok", s)

    def test_detects_node_stack(self):
        repo = self.tmp / "node"
        repo.mkdir()
        (repo / "package.json").write_text(json.dumps({"name": "x", "dependencies": {"next": "15", "mercadopago": "2"}}), encoding="utf-8")
        out = json.dumps(self.run_check(repo)).lower()
        self.assertTrue("node" in out or "next" in out, out[:400])

    # --- Cookies y rastreo: lo que se exige depende de la plataforma detectada.

    def make_repo(self, name: str, files: dict) -> Path:
        repo = self.tmp / name
        for rel, content in files.items():
            p = repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        return repo

    GTAG = "<html><script async src=\"https://www.googletagmanager.com/gtag/js\"></script>" \
           "<script>gtag('config', 'G-X');</script></html>"

    def test_web_trackers_require_cookie_policy_and_consent(self):
        repo = self.make_repo("ck_web", {"index.html": self.GTAG})
        report = self.run_check(repo, "--no-public")
        s = self.states(report)
        self.assertIn("web", report["assumed"]["platforms"])
        self.assertEqual(s.get("COOKIES.md"), "falta", s)
        # Sin usuarios en UE/UK el banner es recomendado y no cuenta como faltante.
        self.assertEqual(s.get("Consentimiento de cookies (UI)"), "recomendado", s)
        eu = self.run_check(repo, "--no-public", "--eu-users")
        self.assertEqual(self.states(eu).get("Consentimiento de cookies (UI)"), "falta")
        self.assertEqual(eu["missing_count"], report["missing_count"] + 1)
        self.assertEqual(self.states(self.run_check(repo, "--no-public", "--jurisdiction", "EU"))
                         .get("Consentimiento de cookies (UI)"), "falta")

    def test_web_consent_library_counts_as_banner(self):
        repo = self.make_repo("ck_consent", {
            "index.html": self.GTAG,
            "package.json": json.dumps({"name": "x", "dependencies": {"vanilla-cookieconsent": "3"}})})
        s = self.states(self.run_check(repo, "--no-public", "--eu-users"))
        self.assertEqual(s.get("Consentimiento de cookies (UI)"), "ok", s)

    def test_cookieless_analytics_needs_no_cookie_policy(self):
        repo = self.make_repo("ck_plausible", {
            "index.html": "<html><script defer data-domain=\"x.com\" src=\"https://plausible.io/js/script.js\"></script></html>"})
        report = self.run_check(repo, "--no-public", "--eu-users")
        s = self.states(report)
        self.assertEqual(s.get("COOKIES.md"), "no aplica", s)
        self.assertEqual(s.get("Consentimiento de cookies (UI)"), "no aplica", s)
        self.assertTrue(report["assumed"]["personal_data"])

    def test_mobile_idfa_sdk_requires_att_key(self):
        files = {"package.json": json.dumps({"name": "x", "dependencies": {
                     "expo": "51", "react-native": "0.74", "react-native-appsflyer": "6"}}),
                 "ios/App/Info.plist": "<plist><dict><key>CFBundleName</key><string>x</string></dict></plist>"}
        repo = self.make_repo("ck_mobile", files)
        report = self.run_check(repo, "--no-public")
        s = self.states(report)
        self.assertIn("mobile", report["assumed"]["platforms"])
        self.assertNotIn("web", report["assumed"]["platforms"])
        self.assertEqual(s.get("ATT (iOS)"), "falta", s)
        self.assertEqual(s.get("PRIVACY.md § rastreo"), "falta", s)
        self.assertEqual(s.get("COOKIES.md"), "no aplica", s)
        (repo / "ios" / "App" / "Info.plist").write_text(
            "<plist><dict><key>NSUserTrackingUsageDescription</key><string>Para medir campañas.</string></dict></plist>",
            encoding="utf-8")
        self.assertEqual(self.states(self.run_check(repo, "--no-public")).get("ATT (iOS)"), "ok")

    def test_desktop_telemetry_requires_optout_and_privacy_section(self):
        repo = self.make_repo("ck_electron", {
            "package.json": json.dumps({"name": "x", "dependencies": {"electron": "31", "posthog-node": "4"}}),
            "PRIVACY.md": "# Privacidad\n\n## Datos\n" + "Qué datos guardamos y para qué. " * 20})
        report = self.run_check(repo, "--no-public")
        s = self.states(report)
        self.assertIn("desktop", report["assumed"]["platforms"])
        # Next como renderer de Electron no es un sitio: sin config de deploy web, no hay COOKIES.md.
        nx = self.make_repo("ck_electron_next", {"package.json": json.dumps({"name": "x", "dependencies": {
            "electron": "31", "next": "15", "posthog-js": "1"}})})
        self.assertEqual(self.run_check(nx, "--no-public")["assumed"]["platforms"], ["desktop"])
        (nx / "vercel.json").write_text("{}", encoding="utf-8")
        self.assertIn("web", self.run_check(nx, "--no-public")["assumed"]["platforms"])
        self.assertEqual(s.get("Opt-out de telemetría"), "falta", s)
        self.assertEqual(s.get("PRIVACY.md § rastreo"), "incompleto", s)
        (repo / "main.js").write_text("if (process.env.DO_NOT_TRACK) telemetry.disable()\n", encoding="utf-8")
        with (repo / "PRIVACY.md").open("a", encoding="utf-8") as f:
            f.write("\n## Telemetría\n\nPostHog: eventos de uso anónimos. Se desactiva con DO_NOT_TRACK=1.\n")
        s = self.states(self.run_check(repo, "--no-public"))
        self.assertEqual(s.get("Opt-out de telemetría"), "ok", s)
        self.assertEqual(s.get("PRIVACY.md § rastreo"), "ok", s)

    def test_no_trackers_means_nothing_applies(self):
        repo = self.make_repo("ck_cli", {"pyproject.toml": "[project]\nname = \"x\"\n"})
        s = self.states(self.run_check(repo, "--no-public"))
        for item in ("COOKIES.md", "Consentimiento de cookies (UI)", "ATT (iOS)",
                     "Opt-out de telemetría", "PRIVACY.md § rastreo"):
            self.assertIn(s.get(item), ("no aplica", None), (item, s))

    def test_cli_source_under_bin_is_scanned(self):
        # bin/ es donde muchas CLIs (Node, Go, Ruby) tienen su codigo: no se puede saltear a ciegas.
        repo = self.make_repo("bin_cli", {
            "package.json": json.dumps({"name": "x", "bin": {"x": "bin/cli.js"}}),
            "bin/cli.js": "const posthog = require('posthog-node')\n"})
        report = self.run_check(repo, "--no-public")
        self.assertIn("posthog", report["tracker_names"], report["tracker_names"])
        self.assertEqual(self.states(report).get("Opt-out de telemetría"), "falta")

    def test_dotnet_build_output_under_bin_is_skipped(self):
        repo = self.make_repo("bin_dotnet", {
            "App.csproj": "<Project />",
            "bin/Debug/net8.0/App.deps.json": "{\"stripe\": \"1\", \"posthog\": \"1\"}"})
        report = self.run_check(repo, "--no-public")
        self.assertNotIn("payments", report["signals"], report["signals"])
        self.assertEqual(report["tracker_names"], [])

    def test_mention_of_optout_is_not_an_optout(self):
        files = {"package.json": json.dumps({"name": "x", "dependencies": {"electron": "31", "posthog-node": "4"}})}
        repo = self.make_repo("optout_prose", {**files, "main.js": "// TODO: agregar un opt_out mas adelante\n"})
        self.assertEqual(self.states(self.run_check(repo, "--no-public")).get("Opt-out de telemetría"), "falta")
        real = self.make_repo("optout_real", {**files, "main.js": "posthog.opt_out_capturing()\n"})
        self.assertEqual(self.states(self.run_check(real, "--no-public")).get("Opt-out de telemetría"), "ok")
        flag = self.make_repo("optout_flag", {**files, "main.js": "const optOut = process.argv.includes('--no-telemetry')\n"})
        self.assertEqual(self.states(self.run_check(flag, "--no-public")).get("Opt-out de telemetría"), "ok")


class TestSkillMetadata(unittest.TestCase):
    TEXT = (ROOT / "SKILL.md").read_text(encoding="utf-8")

    def frontmatter(self) -> str:
        m = re.match(r"---\n(.*?)\n---\n", self.TEXT, re.S)
        self.assertTrue(m, "SKILL.md no empieza con frontmatter")
        return m.group(1)

    def test_description_states_when_to_use_it(self):
        desc = re.search(r'^description:\s*"(.*)"$', self.frontmatter(), re.M).group(1)
        self.assertTrue(desc.startswith("Use when"), desc[:60])
        for phrase in ("baseline", "revis"):
            self.assertIn(phrase, desc.lower())

    def test_frontmatter_has_semver_version(self):
        self.assertRegex(self.frontmatter(), r'(?m)^version:\s*"\d+\.\d+\.\d+"$')

    def test_legal_reference_is_not_stale(self):
        # La normativa AR vence: pasados 6 meses desde la ultima verificacion, hay que reverificar.
        dates = re.findall(r"\*\*Última verificación: (\d{4}-\d{2}-\d{2})\.\*\*", self.TEXT)
        self.assertEqual(len(dates), 1, dates)
        self.assertIn(f"Estado al {dates[0]}", self.TEXT, "la tabla de normas y la fecha de verificacion divergen")
        verified = datetime.date.fromisoformat(dates[0])
        # Aviso, no falla: el vencimiento no es un error del codigo y no debe dejar el CI en rojo.
        if datetime.date.today() > add_months(verified, 6):
            warnings.warn(f"Apéndice A verificado el {dates[0]}: pasaron mas de 6 meses, reverificar las normas")

    def test_add_months_clamps_end_of_month(self):
        self.assertEqual(add_months(datetime.date(2026, 8, 31), 6), datetime.date(2027, 2, 28))
        self.assertEqual(add_months(datetime.date(2026, 10, 8), 6), datetime.date(2027, 4, 8))


class TestDrift(unittest.TestCase):
    def run_drift(self, base: Path):
        env = {**os.environ, "CLAUDE_CONFIG_DIR": str(base)}
        return subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "tools" / "drift.py")],
                              capture_output=True, text=True, encoding="utf-8", env=env)

    def test_detects_identical_and_drifted_copies(self):
        base = Path(tempfile.mkdtemp())
        synced = base / "skills" / "synced" / "abc" / "repo-baseline"
        synced.mkdir(parents=True)
        (synced / "SKILL.md").write_bytes((ROOT / "SKILL.md").read_bytes())
        r = self.run_drift(base)
        self.assertEqual(r.returncode, 0, r.stdout)
        (synced / "SKILL.md").write_text("editado en claude.ai", encoding="utf-8")
        r = self.run_drift(base)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("DISTINTA", r.stdout)

    def test_drift_report_survives_a_cp1252_console(self):
        # La consola de Windows por defecto no es UTF-8: el reporte no puede crashear al imprimir.
        base = Path(tempfile.mkdtemp())
        synced = base / "skills" / "synced" / "abc" / "repo-baseline"
        synced.mkdir(parents=True)
        (synced / "SKILL.md").write_text("editado en claude.ai", encoding="utf-8")
        env = {**os.environ, "CLAUDE_CONFIG_DIR": str(base), "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}
        r = subprocess.run([sys.executable, str(ROOT / "tools" / "drift.py")],
                           capture_output=True, env=env)
        self.assertNotIn(b"UnicodeEncodeError", r.stderr, r.stderr[-300:])
        self.assertEqual(r.returncode, 1, r.stderr[-300:])


if __name__ == "__main__":
    unittest.main()
