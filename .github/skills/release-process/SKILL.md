---
name: release-process
description: Test, version, tag, document, and publish a Daily Newsletter release and container package.
---

# Release process

Use this skill when preparing a production or development release of this repository.

1. Check the worktree and current release/tag state. Keep unrelated user changes intact.
2. Run the test suite with `python -m unittest discover -s tests`. Resolve failures before release.
3. Choose the release version using the convention in `README.md`: production is `YYYY-MM-DD`; development is `YYYY-MM-DD-betaN`, starting at `beta1` and incrementing for each beta on that UTC date. Never reuse an existing tag.
4. Update the release notes in `README.md` and every default image-tag reference in `.env.example`, `docker-compose.yml`, and `docker-compose.casaos.yml`.
5. Confirm the changed documentation, tests, and version references are consistent. Build the container locally before tagging: if `docker info` fails, start the daemon with `nohup dockerd >/tmp/dockerd.log 2>&1 </dev/null &` and wait for it. Run `docker build -t ghcr.io/thijshereygers1/mypersonalnews_app:<version> .`, start it with a test `ADMIN_PASSWORD`, and confirm `/health` returns 200 before continuing. A failed build or health check blocks the release; if Docker truly cannot run, report that instead of skipping silently.
6. Commit the release changes, then create and push the matching Git tag. Mark development releases as pre-releases.
7. Publish the GitHub release with concise notes. The tag-publish workflow builds and pushes the multi-architecture container to `ghcr.io/thijshereygers1/mypersonalnews_app`.
8. Verify the workflow completed successfully and that the GitHub release and package show the new tag. Report any unavailable publishing permissions or failed checks rather than claiming success.
