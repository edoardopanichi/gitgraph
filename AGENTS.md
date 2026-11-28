# Notes for AI agents working on gitgraph

Read README.md (what gitgraph does) and TESTING.md (how to test it, and what was verified on
each OS) before changing anything.

## Git workflow: merge, never rebase

- Branches: `main`, `development`, `feature/<name>`, `bugfix/<name>`.
- Work happens on a feature or bugfix branch made from `main` (or `development`).
- To bring the branch up to date, **merge `main` (or `development`) into the branch** and
  solve the conflicts there, on the branch. Do not rebase the branch onto `main` and do not
  rewrite its history (no `git rebase`, no force-push of shared branches).
- When the feature is complete and tested on the up-to-date branch, merge the branch back
  into `main` with a merge commit (`git merge --no-ff <branch>`). Because conflicts were
  already solved on the branch, this final merge should be clean.

```sh
git switch feature/<name>
git fetch origin
git merge origin/main          # solve conflicts here, run the tests
git switch main
git merge --no-ff feature/<name>
```

## Before merging into main

- `python -m pytest -rs` passes with no unexpected skips (`test_ui.py` needs Node.js >= 20
  and a Chromium browser), and `node --test tests/js/*.test.js` passes.
- After a change to loading, layout, drawing or labels: `pytest -m large -v -s`.
- Update README.md / TESTING.md when behaviour changes, and CHANGELOG.md.

## Releases

Users install from `main` with pipx and `pipx upgrade gitgraph` installs only a higher
version, so a release is:

1. On the branch: bump `__version__` in `src/gitgraph/__init__.py` and add the version to
   CHANGELOG.md.
2. Merge into `main` (`--no-ff`), then tag that commit and push both:
   `git tag v1.2.3 && git push origin main v1.2.3`. Tags are `vX.Y.Z`; a tag on `main` also
   runs the large-repository check in CI.

Everything merged into `main` reaches users with the next release, and `main` is what a new
`pipx install` gets, so merge only finished, tested work.
