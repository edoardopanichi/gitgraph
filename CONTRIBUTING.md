# Contributing to gitgraph

Bug reports, ideas and pull requests are welcome.

## Reporting a bug

Open an issue with:

- `gitgraph --version`, `git --version`, `python --version`, your OS and browser;
- what you ran and what happened (a screenshot helps for anything visual);
- for author pictures: the output of `GITGRAPH_DEBUG=1 gitgraph` (PowerShell:
  `$env:GITGRAPH_DEBUG=1; gitgraph`). It names the host and the reason a lookup failed; check
  it for email addresses you don't want to post.

## Development

gitgraph has no runtime dependencies: Python >= 3.8 and git. The tests also need pytest, and
the UI tests Node.js >= 20 and a Chromium-family browser.

```sh
git clone https://github.com/edoardopanichi/gitgraph.git
cd gitgraph
python -m venv .venv
.venv/bin/pip install -e ".[dev]"     # Windows: .venv\Scripts\pip install -e ".[dev]"
.venv/bin/python -m pytest -rs        # check the skip summary: a skipped UI test is not a pass
node --test tests/js/*.test.js
.venv/bin/gitgraph /path/to/any/repo  # run your working copy
```

After a change to loading, layout, drawing or labels, also run the large-repository check
(`pytest -m large -v -s`, clones git/git). [TESTING.md](TESTING.md) explains the test tools
and what to check by hand on each operating system.

## Pull requests

- One topic per pull request, with a test that fails without the change.
- Keep it dependency-free: standard library only in Python, no frameworks or CDNs in the page.
- Update README.md / TESTING.md when behaviour changes, and CHANGELOG.md.
- Branches are brought up to date by **merging** `main` into them (no rebase, no force-push);
  see [AGENTS.md](AGENTS.md).

By contributing you agree that your contribution is licensed under the [MIT license](LICENSE).
