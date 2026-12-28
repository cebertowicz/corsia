## Scope

<!-- State the current authorization and the exact in/out fence. Reviewer findings do not expand it. -->

- Authorized by:
- In:
- Out / parked:
- Approved PRD + acceptance criteria, or `no-contract-change: <reason>`:

## Change

<!-- What changed, why this is the smallest correct root-cause fix, and the named state owner for stateful work. -->

## Release note

<!-- If this PR changes what a person sees or does, add one plain line in a new file named after the branch, with - for each / (for contrib/123-faster-search: changelog.d/contrib-123-faster-search.md), not in CHANGELOG.md. If it changes or repairs something not yet in a release, edit the existing note if needed instead of adding one. Internal-only PRs add none. -->

- Release note file added or edited (or none):

## First-pass evidence

<!-- Link author-time evidence where it already lives; do not transcribe it into the PR. -->

- Work object containing current author-time evidence:
- Relevant tests/build/browser proof:
- Same-criteria local review evidence (SHA-bound preflight receipt when available):
- Fresh-eyes refutation:

## Review attribution

<!-- On follow-up heads: author first-pass defect, fix regression, reviewer noise, or infrastructure error; include evidence. -->

- First reviewable head:
- Prior reviewed head:
- Disposition:

## Risk and rollout

<!-- Failure/transition matrix for stateful work; migration, rollback, and release impact where applicable. -->

- Scale budget (request path, list, stream, store, or background job; else `n/a: <reason>`): queries per request, worst-case rows read for the largest parent at current production volume and at 10x, and the load-time target with how it was measured before and after:
