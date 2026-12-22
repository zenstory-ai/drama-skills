import ast
import re
import subprocess
import unittest
from pathlib import Path

from tests.private_release_gate import load_private_terms


SUITE = Path(__file__).resolve().parents[1]
SHIPPED_SKILLS = SUITE / "skills"
DASHBOARD_SERVER = SHIPPED_SKILLS / "short-drama/scripts/dashboard_server.py"
PROVIDER_ADAPTER = SHIPPED_SKILLS / "short-drama-produce/scripts/provider_adapters.py"
ALLOWED_PROVIDER_URLS = {
    "skills/short-drama-produce/scripts/provider_adapters.py": {
        "https://api.openai.com/v1",
        "https://ark.cn-beijing.volces.com/api/v3",
        "https://api.minimax.io/v1",
        "https://api.minimax.io/v2",
        "https://api.hiapi.sh",
    },
    "skills/short-drama-produce/SKILL.md": {
        "https://hiapi.ai/invite/drama-skills?utm_source=github&utm_medium=sponsor&utm_campaign=drama-skills&utm_content=skill_produce",
    },
    "skills/short-drama-produce/references/builtin-providers.md": {
        "https://hiapi.ai/invite/drama-skills?utm_source=github&utm_medium=sponsor&utm_campaign=drama-skills&utm_content=skill_produce",
        "https://ark.cn-beijing.volces.com/api/v3",
        "https://www.volcengine.com/docs/82379/1520757",
        "https://api.openai.com/v1",
        "https://developers.openai.com/api/reference/resources/images/methods/generate",
        "https://developers.openai.com/api/reference/resources/images/methods/edit",
        "https://api.minimax.io/v1",
        "https://platform.minimax.io/docs/api-reference/music-generation",
        "https://platform.minimax.io/docs/api-reference/speech-t2a-http",
        "https://api.minimax.io/v2",
        "https://platform.minimax.io/docs/api-reference/video-generation-v2-create",
        "https://api.hiapi.sh",
        "https://hiapi.ai/invite/drama-skills?utm_source=github&utm_medium=sponsor&utm_campaign=drama-skills&utm_content=skill_doc",
        "https://hiapi.ai/en/docs/api-guides/media-generation",
        "https://hiapi.ai/en/docs/api-references/media-generation/create-task",
        "https://hiapi.ai/docs/models.json",
    },
    # The optional Remotion subtitle route names its own project so the licence
    # question has somewhere to be answered. It is documentation, not an endpoint
    # this suite calls.
    "skills/short-drama-edit/assets/remotion/README.md": {
        "https://github.com/remotion-dev/remotion/blob/main/LICENSE.md",
    },
    "skills/short-drama-video-prompts/references/minimax-h3.md": {
        "https://github.com/MiniMax-AI/MiniMax-H3/blob/main/skills/h3-prompt-writing/references/base-en.txt",
        "https://github.com/MiniMax-AI/MiniMax-H3/blob/main/skills/h3-prompt-writing/references/ref-en.txt",
        "https://platform.minimax.io/docs/api-reference/video-generation-v2-create",
        "https://github.com/MiniMax-AI/cli/blob/main/skill/h3-video/references/h3-video.md",
        "https://platform.minimax.io/docs/api-reference/video-generation-v2-h3-context-ir",
    },
    "skills/short-drama-video-prompts/references/seedance-2.0.md": {
        "https://docs.volcengine.com/docs/82379/1520757",
        "https://docs.volcengine.com/docs/82379/2607689",
    },
    "skills/short-drama-video-prompts/references/seedance-2.5.md": {
        "https://docs.volcengine.com/docs/82379/1520757",
        "https://docs.volcengine.com/docs/82379/2607689",
    },
    "skills/short-drama-video-prompts/references/seedance-2.6.md": {
        "https://docs.volcengine.com/docs/ark/seedance-2-5-and-2-6",
        "https://docs.volcengine.com/docs/ark/create-video-generation-task-api",
    },
    "skills/short-drama-video-prompts/references/kling-4.0.md": {
        "https://kling.ai/document-api/api/usage-guide/kling-4-0.md",
        "https://kling.ai/document-api/api/video/4-0/video-omni.md",
        "https://kling.ai/document-api/api/video/4-0/image-to-video.md",
        "https://kling.ai/document-api/api/usage-guide/kling-4-0-prompt-guide.md",
        "https://kling.ai/document-api/api/video/4-0-flash/video-omni.md",
    },
    "skills/short-drama-video-prompts/references/kling-4.5-preview.md": {
        "https://kling.ai/blog/kling45preview-is-now-live-subscribers-get-early-access",
        "https://www.npmjs.com/package/@klingai/plugin-cn/v/1.3.1",
    },
    "skills/short-drama-video-prompts/references/magi-2.md": {
        "https://platform.sand.ai/docs/create-generation/",
        "https://platform.sand.ai/docs/ark-generations",
        "https://sand.ai/blog/magi-2/",
        "https://github.com/SandAI-org/MAGI-2-preview",
    },
    "skills/short-drama-video-prompts/references/happywan.md": {
        "https://help.aliyun.com/zh/model-studio/happywan-video-generation-api-reference",
        "https://developer.aliyun.com/article/1795461",
    },
    "skills/short-drama-video-prompts/references/wan-3.0.md": {
        "https://help.aliyun.com/zh/model-studio/wan3-video-generation-api-reference",
        "https://platform.qianwenai.com/docs/developer-guides/video-generation/wan30-video",
    },
}
RELEASE_TEXT_SUFFIXES = {
    ".ass",
    ".css",
    ".html",
    ".js",
    ".json",
    ".jsonl",
    ".md",
    ".mjs",
    ".py",
    ".srt",
    ".ts",
    ".tsx",
    ".txt",
    ".yaml",
    ".yml",
}


# Modules that open a network connection or talk to a private runtime store.
OUTBOUND_CLIENTS = (
    "socket",
    "urllib.request",
    "http.client",
    "httpx",
    "requests",
    "aiohttp",
    "pymongo",
)


def outbound_clients(source: str) -> list[str]:
    """Outbound client modules a script imports, read from its syntax tree.

    Covers `import` and `from ... import`, plus `__import__("x")` and
    `importlib.import_module("x")` with a literal name. Comments, docstrings
    and strings that merely mention a module do not count.
    """

    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
            imported.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Call) and node.args:
            func = node.func
            dynamic = (isinstance(func, ast.Name) and func.id == "__import__") or (
                isinstance(func, ast.Attribute) and func.attr == "import_module"
            )
            first = node.args[0]
            if dynamic and isinstance(first, ast.Constant) and isinstance(first.value, str):
                imported.add(first.value)
    return sorted(
        name
        for name in imported
        if any(name == item or name.startswith(f"{item}.") for item in OUTBOUND_CLIENTS)
    )


def tracked_paths() -> list[str]:
    # -z, not the default listing: git escapes non-ASCII paths, and every
    # creative path in this repository is Chinese. Quoted names match nothing.
    if not (SUITE / ".git").exists():
        # Skip rather than return nothing: scanning zero files is green.
        raise unittest.SkipTest("no checkout: cannot tell which files ship")
    listing = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=SUITE,
        check=True,
        capture_output=True,
    ).stdout.decode("utf-8")
    return [name for name in listing.split("\0") if name]


def shipped_text_files() -> list[Path]:
    return [
        path
        for path in SHIPPED_SKILLS.rglob("*")
        if path.is_file()
        and path.suffix.lower() in RELEASE_TEXT_SUFFIXES
        and "__pycache__" not in path.parts
    ]


def release_facing_text_files() -> list[Path]:
    # Only tracked files are release-facing. Walking the working tree instead
    # swept in whatever a maintainer kept locally — a showcase project under an
    # ignored path carried real provider responses through this scan, while the
    # published example project was never covered at all.
    roots = ("skills/", "maintainers/", "examples/", "docs/", "evaluations/")
    tracked = tracked_paths()
    selected = [
        name
        for name in tracked
        if name.startswith(roots) or ("/" not in name and name.endswith(".md"))
    ]
    for root in roots:
        # A renamed or removed directory must turn this red, not quietly shrink
        # the scan. Both callers pass on an empty set without noticing, and
        # `assert` would vanish under -O.
        if not any(name.startswith(root) for name in selected):
            raise RuntimeError(f"no tracked file under {root}: scan roots drifted")
    return [
        path
        for path in (SUITE / name for name in selected)
        if path.is_file() and path.suffix.lower() in RELEASE_TEXT_SUFFIXES
    ]


def local_forbidden_terms() -> frozenset[str]:
    # Maintainer-specific source vocabulary lives outside the repository so the
    # shipped tree never carries the terms it screens for. One term per line.
    return load_private_terms(Path(__file__).resolve().parent / "local-terms.txt")


class ShippingBoundaryTests(unittest.TestCase):
    def test_maintainer_private_artifacts_are_local_only(self) -> None:
        ignored = (SUITE / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("maintainers/evals/", ignored)
        self.assertIn("tests/local-terms.txt", ignored)
        private = {"maintainers/evals", "tests/local-terms.txt"}
        self.assertEqual(
            [name for name in tracked_paths() if name.startswith(tuple(private))],
            [],
        )

    def test_shipped_tree_contains_no_cache_or_binary_artifact(self) -> None:
        forbidden = {".pyc", ".pyo", ".so", ".dylib", ".dll", ".exe"}
        tracked = subprocess.run(
            ["git", "ls-files", "skills"],
            cwd=SUITE,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.splitlines()
        findings = [
            relative
            for relative in tracked
            if "__pycache__" in Path(relative).parts
            or Path(relative).suffix.lower() in forbidden
        ]
        self.assertEqual(findings, [])

    def test_shipped_tree_contains_only_declared_provider_urls(self) -> None:
        url = re.compile(r"https?://[^\s)>\]}`\"']+", re.IGNORECASE)
        leaks: list[str] = []
        seen: dict[str, set[str]] = {}
        for path in shipped_text_files():
            relative = path.relative_to(SUITE).as_posix()
            for found in url.findall(path.read_text(encoding="utf-8")):
                seen.setdefault(relative, set()).add(found)
                if found not in ALLOWED_PROVIDER_URLS.get(relative, set()):
                    leaks.append(f"{relative}: {found}")
        self.assertEqual(leaks, [], "URLs shipped in skills tree:\n" + "\n".join(leaks))
        self.assertEqual(
            seen,
            ALLOWED_PROVIDER_URLS,
            "the explicit public-provider URL allowlist drifted",
        )

    def test_shipping_tree_has_no_private_source_or_provider_task_vocabulary(
        self,
    ) -> None:
        # Assemble source-specific terms so the privacy test itself cannot become
        # a fingerprint hit if the maintainer tree is scanned separately.
        forbidden = {
            "mongo" + "db",
            "private" + " corpus",
            "provider" + "task",
            "provider" + "_task",
            "project" + "token",
            "backup" + "_project",
            "entity" + "_collections",
        }
        private_terms = local_forbidden_terms()
        findings: list[str] = []
        for path in shipped_text_files():
            text = path.read_text(encoding="utf-8").casefold()
            for term in sorted(forbidden):
                if term.casefold() in text:
                    findings.append(f"{path.relative_to(SUITE)}: {term}")
            if any(term.casefold() in text for term in private_terms):
                findings.append(
                    f"{path.relative_to(SUITE)}: maintainer-local exact term"
                )
        self.assertEqual(
            findings,
            [],
            "private schema/source or provider task vocabulary shipped:\n"
            + "\n".join(findings),
        )

    def test_private_release_terms_are_absent_from_release_facing_text(self) -> None:
        private_terms = local_forbidden_terms()
        findings = [
            str(path.relative_to(SUITE))
            for path in release_facing_text_files()
            if any(
                term.casefold() in path.read_text(encoding="utf-8").casefold()
                for term in private_terms
            )
        ]
        self.assertEqual(
            findings,
            [],
            "maintainer-local release vocabulary found in: " + ", ".join(findings),
        )

    def test_maintainer_tree_has_no_credentials_or_private_locators(self) -> None:
        patterns = {
            "IPv4 address": re.compile(
                r"(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?(?!\d)"
            ),
            "network URI": re.compile(
                r"\b(?:https?|mongodb(?:\+srv)?|postgres(?:ql)?|mysql|redis)://",
                re.IGNORECASE,
            ),
            "machine path": re.compile(
                r"(?<![\w.])/(?:Users|home|private|var|tmp)/|\b[A-Za-z]:[\\/]"
            ),
            "credential assignment": re.compile(
                r"\b(?:password|passwd|secret|api[_-]?key|access[_-]?token)"
                r"\s*[:=]\s*[^\s<]+",
                re.IGNORECASE,
            ),
            "private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
        }
        maintainer_root = SUITE / "maintainers"
        findings: list[str] = []
        for path in release_facing_text_files():
            if maintainer_root not in path.parents:
                continue
            text = path.read_text(encoding="utf-8")
            for label, pattern in patterns.items():
                if pattern.search(text):
                    findings.append(f"{path.relative_to(SUITE)}: {label}")
        self.assertEqual(
            findings,
            [],
            "private locator or credential material found:\n" + "\n".join(findings),
        )

    def test_shipping_tree_has_no_machine_absolute_paths(self) -> None:
        patterns = {
            "unix": re.compile(r"(?<![\w.])/(?:Users|home|private|var|tmp)/"),
            "windows": re.compile(r"\b[A-Za-z]:[\\/]"),
            "file_url": re.compile(r"\bfile://", re.IGNORECASE),
        }
        findings: list[str] = []
        for path in shipped_text_files():
            text = path.read_text(encoding="utf-8")
            for name, pattern in patterns.items():
                if pattern.search(text):
                    findings.append(f"{path.relative_to(SUITE)}: {name}")
        self.assertEqual(findings, [], "machine paths shipped:\n" + "\n".join(findings))

    def test_examples_are_portable_text_without_media_locators_or_placeholders(
        self,
    ) -> None:
        """`examples/` is copied by creators as-is: plain UTF-8 text, nothing local."""

        patterns = {
            "URL": re.compile(r"\b(?:https?|file)://", re.IGNORECASE),
            "machine path": re.compile(
                r"(?<![\w.])/(?:Users|home|private|var|tmp)/|\b[A-Za-z]:[\\/]"
            ),
            "IPv4 address": re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])"),
            "unfilled placeholder": re.compile(r"<(?!!--)[^>\n]+>"),
        }
        text_suffixes = {".md", ".json", ".jsonl", ".txt"}
        examples = [name for name in tracked_paths() if name.startswith("examples/")]
        self.assertTrue(examples)
        findings: list[str] = []
        for relative in examples:
            path = SUITE / relative
            if path.is_symlink():
                findings.append(f"{relative}: symlink")
                continue
            if path.suffix.lower() not in text_suffixes:
                findings.append(f"{relative}: not a text example")
                continue
            try:
                text = path.read_bytes().decode("utf-8")
            except UnicodeDecodeError:
                findings.append(f"{relative}: not UTF-8")
                continue
            if "\x00" in text:
                findings.append(f"{relative}: NUL byte")
            for label, pattern in patterns.items():
                if pattern.search(text):
                    findings.append(f"{relative}: {label}")
        self.assertEqual(findings, [], "examples are not portable:\n" + "\n".join(findings))

    def test_deterministic_scripts_do_not_import_network_or_private_runtime_clients(
        self,
    ) -> None:
        outbound_scripts: set[Path] = set()
        for path in SHIPPED_SKILLS.rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            # The dashboard is an explicit loopback HTTP service, not a
            # deterministic production script. Its separate boundary test below
            # permits server/parser modules but still forbids outbound clients.
            if path == DASHBOARD_SERVER:
                continue
            if outbound_clients(path.read_text(encoding="utf-8")):
                outbound_scripts.add(path)
        self.assertEqual(
            {path.relative_to(SUITE) for path in outbound_scripts},
            {PROVIDER_ADAPTER.relative_to(SUITE)},
            "only the explicit production provider adapter may import an outbound client",
        )

    def test_dashboard_server_imports_no_outbound_or_private_runtime_client(
        self,
    ) -> None:
        self.assertEqual(
            outbound_clients(DASHBOARD_SERVER.read_text(encoding="utf-8")),
            [],
            "dashboard must remain a local server without outbound clients",
        )

    def test_outbound_client_detection_reads_code_not_text(self) -> None:
        caught = (
            "import json, socket\n",
            "from urllib import request\n",
            "import urllib.request as fetch\n",
            "def load():\n    return __import__('requests')\n",
            "import importlib\nhttp = importlib.import_module('http.client')\n",
        )
        for source in caught:
            with self.subTest(source=source):
                self.assertNotEqual(outbound_clients(source), [])
        ignored = (
            '"""Never write `import requests` here."""\n',
            "# import socket\n",
            "import urllib.parse\nimport json\n",
        )
        for source in ignored:
            with self.subTest(source=source):
                self.assertEqual(outbound_clients(source), [])

    def test_every_shipped_script_declares_the_documented_python_floor(self) -> None:
        """A creator-invoked script must state its own floor, and both READMEs
        must quote the same one. Otherwise the floor drifts silently upward the
        first time someone reaches for a newer standard-library API."""

        declaration = re.compile(r"^MINIMUM_PYTHON = \((\d+), (\d+)\)$", re.MULTILINE)
        declared: dict[str, tuple[int, int]] = {}
        for path in sorted(SHIPPED_SKILLS.rglob("scripts/*.py")):
            if "__pycache__" in path.parts:
                continue
            found = declaration.search(path.read_text(encoding="utf-8"))
            self.assertIsNotNone(
                found, f"{path.relative_to(SUITE)} declares no MINIMUM_PYTHON"
            )
            assert found is not None
            declared[str(path.relative_to(SUITE))] = (
                int(found.group(1)),
                int(found.group(2)),
            )
        self.assertTrue(declared, "no shipped scripts were scanned")
        self.assertEqual(
            len(set(declared.values())),
            1,
            f"shipped scripts disagree on the Python floor: {declared}",
        )
        major, minor = next(iter(declared.values()))
        for readme in ("README.md", "README_EN.md"):
            self.assertIn(
                f"Python {major}.{minor}",
                (SUITE / readme).read_text(encoding="utf-8"),
                f"{readme} does not document the Python {major}.{minor} floor",
            )


if __name__ == "__main__":
    unittest.main()
