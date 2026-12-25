from pathlib import Path
import re
import tomllib

from core.cli import build_parser

ROOT = Path(__file__).resolve().parent.parent


def test_env_example_documents_all_config_env_vars() -> None:
    config_src = (ROOT / "infra" / "config.py").read_text(encoding="utf-8")
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")

    from_env_section = config_src.split("def from_env", 1)[1].split("\ndef ", 1)[0]
    found_vars = set(re.findall(r'"(OPENCLAWN_[A-Z0-9_]+)"', from_env_section))
    assert found_vars, "Expected OPENCLAWN_* env vars in infra/config.py::from_env"

    required_extra = {"ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY", "TAVILY_API_KEY"}
    missing = sorted(v for v in (found_vars | required_extra) if v not in env_example)
    assert not missing, f"Missing env vars in .env.example: {missing}"


def test_markdown_internal_links_and_readme_accuracy() -> None:
    md_files = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]
    broken: list[str] = []
    for md in md_files:
        text = md.read_text(encoding="utf-8")
        for match in re.finditer(r"\[([^\]]+)\]\(([^)#]+)", text):
            target = match.group(2).strip()
            if not target or target.startswith(("http://", "https://", "mailto:")):
                continue
            resolved = (md.parent / target).resolve()
            if not resolved.exists():
                broken.append(f"{md.relative_to(ROOT)} -> {target}")
    assert not broken, f"Broken internal markdown links: {broken}"

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "GOOGLE_API_KEY" in readme
    assert "GEMINI_API_KEY" not in readme
    assert (
        "https://github.com/user-attachments/assets/00d271d6-ef54-4435-81c2-22434ae3ddce" in readme
    )
    assert "28 total" not in readme


def test_pyproject_build_system_and_cli_subcommands() -> None:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "build-system" in data
    assert data["build-system"]["build-backend"] == "setuptools.build_meta"
    assert data["project"]["scripts"]["openclawn"] == "core.cli:main"

    parser = build_parser()
    eval_args = parser.parse_args(["eval", "--live", "--json"])
    assert eval_args.command == "eval"
    assert eval_args.live is True
    assert eval_args.json is True

    subparsers_actions = [a for a in parser._actions if hasattr(a, "choices") and a.choices]
    assert subparsers_actions
    commands = set(subparsers_actions[0].choices.keys())
    assert {"run", "audit-verify", "policy-test", "serve", "eval"}.issubset(commands)


def test_no_orphaned_demo_binaries() -> None:
    assert not (ROOT / "assets" / "demo.gif").exists()
    assert not (ROOT / "assets" / "demo.mp4").exists()
    assert (ROOT / "assets" / "OpenClawn.jpeg").exists()
