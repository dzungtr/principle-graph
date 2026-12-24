# Releasing

## Method
Manual, with `scripts/release.py`. There is no CI. A release is a git tag plus a GitHub
Release with five files: three standalone `pg` binaries, the wheel and `SHA256SUMS`. The same
wheel goes into a container image, `ghcr.io/dzungtr/principle-graph`, for `linux/amd64` and
`linux/arm64`, tagged `X.Y.Z` and `latest`. Nothing is published to PyPI.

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

3. Run the full test suite, then build and smoke-test every binary and the image for both
   platforms. The files go to `build/release-vX.Y.Z/`, the images to the local Docker store:

   ```sh
   python3.12 scripts/release.py build
   ```

4. Write what changed for users, with PR numbers, in `build/notes.md`: one summary line,
   then a `## Changes` list. Leave out install instructions; `publish` adds them.

5. Log Docker in to the registry, then push the images, tag the commit and publish:

   ```sh
   gh auth token | docker login ghcr.io -u "$(gh api user -q .login)" --password-stdin
   python3.12 scripts/release.py publish build/notes.md
   ```

If `publish` fails halfway, run it again: it reuses the tag and the draft release. It never
moves a git tag or changes a release that is already public.

## Verify
```sh
python3.12 scripts/release.py verify X.Y.Z
```

The image is checked without a login. GitHub creates a new package as private, so after the
first image release this fails until someone sets the package to public, once, under
<https://github.com/users/dzungtr/packages/container/principle-graph/settings>.
GitHub does not let a public package become private again. Versions up to 0.2.0 have no
image.

## Prerequisites
- macOS on Apple Silicon with Python 3.12, for the macOS binary.
- Docker running, able to run `linux/amd64` and `linux/arm64` containers.
- `gh` logged in to an account with write access to `dzungtr/principle-graph`, and git push
  access to the same repository.
- That account's token needs the `write:packages` scope, to push the image.
