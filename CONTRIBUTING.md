# Contributing to `ctxhud`

Thanks for helping make AI coding agent observability better! `ctxhud` is maintained by **gorbenborgen-maker** under the Apache License 2.0.

## Development Setup

```bash
git clone https://github.com/gorbenborgen-maker/ctxhud.git
cd ctxhud
python -m venv .venv
# Linux/macOS:
source .venv/bin/activate
# Windows PowerShell:
# .\.venv\Scripts\Activate.ps1

pip install -e ".[dev,system]"
```

## Quality Gates

Before opening a pull request, make sure all checks pass cleanly:

```bash
ruff check src tests
pytest -W error -v
ctxhud --demo --once --json > /dev/null
```

## Design Principles

- **Zero outbound network access** — every feature must work fully offline (loopback only for local LLM servers).
- **Read-only by default** — never mutate agent transcripts, SQLite stores, or user settings without explicit opt-in flags (e.g., `ctxhud hooks --apply`).
- **Cross-platform reliability** — preserve Windows `SafeFileTailer` sharing flags and legacy `conhost.exe` ASCII fallback compatibility.
- **No external CDN assets** — HTML/SVG exports must remain self-contained single files.

## License

By contributing, you agree that your contributions will be licensed under the [Apache License 2.0](LICENSE).
