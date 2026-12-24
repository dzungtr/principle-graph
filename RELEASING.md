# Releasing

## Method
Manual, with `scripts/release.py`. There is no CI. A release is a git tag plus a GitHub
Release with five files: three standalone `pg` binaries, the wheel and `SHA256SUMS`.
Nothing is published to PyPI.

## Components
| Name | Path | Files carrying the version | Changelog | Tag format |
|---|---|---|---|---|
| principle-graph | `.` | `pyproject.toml`, `nix/package.nix` | GitHub Release notes, no file in the repo | `vX.Y.Z` |

## Version rule
The person releasing chooses `major`, `minor`, `patch` or an exact `X.Y.Z`. If they do not
say, it is a patch.

## Steps
Run everything in a worktree, never in the main workspace. No step runs in CI.

1. Bump the version in its own PR, then squash-merge it:

   ```sh
   git fetch origin --tags
   git worktree add --detach .worktrees/release origin/main
   cd .worktrees/release
   VERSION=$(python3.12 scripts/release.py bump minor)   # or major, patch, X.Y.Z
   git switch -c "chore/release-$VERSION"
   git commit -am "chore: bump version to $VERSION"
   git push -u origin HEAD
   gh pr create --fill
   gh pr merge --squash
   ```

2. Check out the merged bump commit, which is the commit that gets tagged:

   ```sh
   git fetch origin
   git switch --detach "$(gh pr view "chore/release-$VERSION" --json mergeCommit -q .mergeCommit.oid)"
   ```

3. Run the full test suite, then build and smoke-test every binary. The files go to
   `build/release-vX.Y.Z/`:

   ```sh
   python3.12 scripts/release.py build
   ```

4. Write what changed for users, with PR numbers, in `build/notes.md`: one summary line,
   then a `## Changes` list. Leave out install instructions; `publish` adds them.

5. Tag the commit and publish:

   ```sh
   python3.12 scripts/release.py publish build/notes.md
   ```

If `publish` fails halfway, run it again: it reuses the tag and the draft release. It never
moves a tag or changes a release that is already public.

## Verify
```sh
python3.12 scripts/release.py verify X.Y.Z
```

## Prerequisites
- macOS on Apple Silicon with Python 3.12, for the macOS binary.
- Docker running, able to run `linux/amd64` and `linux/arm64` containers.
- `gh` logged in to an account with write access to `dzungtr/principle-graph`, and git push
  access to the same repository.
