# Contributing

Thanks for your interest in pipewright. Bug reports, ideas and pull requests are welcome.

## Set up

pipewright needs Python 3.10 or later and git.

```bash
git clone https://github.com/adamdharris/pipewright.git
cd pipewright
python -m venv .venv
source .venv/bin/activate
python -m pip install pyyaml markdown jinja2 pytest ruff
```

## Run the tests

```bash
python -m pytest tests -q
```

The suite needs no database and no network. A change that breaks a test, or adds behaviour without a test, will be asked to fix that before review.

## Run the legislation example

The [legislation case study](examples/legislation) runs the whole pipeline on public data and needs no cloud account.

```bash
python examples/legislation/workspace.py ../legislation-workspace
python scripts/modernise.py legislation --workspace ../legislation-workspace
```

Open the report at `../legislation-workspace/.modernise/analysis/legislation/html/index.html`.

## Submit a pull request

1. Open an issue first for anything larger than a small fix, so the approach can be agreed.
2. Fork the repository and branch from `main`.
3. Keep each pull request to one change, with tests.
4. Use the terms defined in [GLOSSARY.md](GLOSSARY.md) as they are defined there.
5. Never add real customer, employer or production names, credentials or data to code, tests, fixtures or docs. Use neutral examples such as `acme` and `ANALYTICS_RAW_DB`.
6. Run the tests and the example before you push, then open the pull request against `main` and fill in the template.

By contributing you agree that your contribution is licensed under the [MIT licence](LICENSE).

## Conduct

Everyone taking part follows the [Code of Conduct](CODE_OF_CONDUCT.md).
