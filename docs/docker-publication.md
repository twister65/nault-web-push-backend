# Docker Hub release publishing

Image repository: [`twister32/nault-web-push-backend`](https://hub.docker.com/r/twister32/nault-web-push-backend).

Normal pushes (including tags) and pull requests only build and test both Linux architectures. They do not authenticate to Docker Hub for this fork.

## Enable publication only after acceptance

Before enabling, complete the real PWA/backend integration with a private RsNano node in an isolated lab, review licenses, base-image digests, vulnerability reports, SBOM, provenance and backup/restore requirements. The CI smoke tests are not a substitute for these reviews. Complete backend release acceptance before v1.0.0.

In GitHub repository settings:

- Repository secrets: `DOCKERHUB_USERNAME` (twister32) and `DOCKERHUB_TOKEN` (dedicated read/write PAT). Never expose these in logs, builds or public PRs.
- Under **Environments**, configure `dockerhub-release` with release-tag restrictions and required reviewers where supported. The publication job uses this environment; it does not itself configure approval rules.
- Keep Actions repository variable `DOCKERHUB_PUBLISH` unset or `false` until the maintainer authorizes production publishing. Set it to the literal value `true` only after acceptance.
- In Docker Hub, configure specific version tags as immutable if available (for example regex `^[0-9]+\.[0-9]+\.[0-9]+$`). The workflow additionally refuses to replace an existing exact version tag or proceed on ambiguous registry responses.

## Trigger

Publish the stable GitHub Release for a tag matching `vMAJOR.MINOR.PATCH`, on a commit contained in `main`. Drafts, prereleases, non-version tags, and versions below 1.0.0 cannot publish. A released event triggers publishing only when enabled. GitHub may suppress release events generated using its own workflow token; in that case manually dispatch the workflow on the **release tag**, using a maintainer account:

```sh
gh workflow run docker.yml --repo twister65/nault-web-push-backend --ref v1.0.0 -f publish=true
```

The version above is illustrative. A manual dispatch does not bypass the enable flag, stable published GitHub Release check, tag/commit ancestry check or platform tests. A regular manual validation uses `publish=false` and never logs in.

The release job downloads only the exact archives tested in this run, verifies SHA-256, architecture and revision labels, pushes the architecture-specific tags and assembles the canonical multi-architecture version tag from their registry digests. It verifies both digest/platform entries. Example: `twister32/nault-web-push-backend:1.0.0` (plus `-amd64` and `-arm64` staging/platform tags). No floating `latest` or major/minor aliases are created yet; use the exact version or verified digest. Failed publication can leave architecture tags behind; investigate before retrying. Do not remove or overwrite a published version to retry.

After publication, verify the manifest and pull on both architectures:
```sh
docker buildx imagetools inspect twister32/nault-web-push-backend:1.0.0
docker pull twister32/nault-web-push-backend:1.0.0
```

The tested image archives do not include BuildKit SBOM or provenance attestations; these and vulnerability scans remain explicit release-review tasks. No Docker Hub publication is needed to validate CI, and no Web Push notification or deployment hook is triggered by building/pushing these images.
