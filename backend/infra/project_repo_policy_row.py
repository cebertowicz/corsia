"""Strict parsing of persisted repository policy rows."""


def policy_from_row(project_id: str, row):
    """Return a canonical policy, or None for malformed stored values."""
    from infra.project_repo_policy import RepoPolicy, _valid_repo_name
    from infra.project_repo_binding import persisted_repo_path as _persisted_repo_path

    repo_name = _valid_repo_name(row['repo_name'])
    repo_path = _persisted_repo_path(row['repo_path'])
    pinned = row['pinned_branch']
    protection = row['protect_base_checkout']
    if (repo_name is None or repo_path is None or type(protection) is not int or protection not in (0, 1)
            or (pinned is not None and (not isinstance(pinned, str) or not pinned or pinned != pinned.strip()))):
        return None
    return RepoPolicy(project_id=project_id, repo_name=repo_name, path=repo_path,
                      pinned_branch=pinned, protect_base_checkout=bool(protection))
