"""Pure version-ladder planning, separate from migration execution and backups."""


class MigrationError(RuntimeError):
    """A migration refused or failed; the database is unchanged."""


def plan_steps(from_version, to_version, migrations):
    """Return ordered source versions, refusing downgrade, data below the first step or a gap."""
    if from_version > to_version:
        raise MigrationError(
            f"database schema version {from_version} is newer than this build's"
            f" {to_version}; a newer CORSIA wrote it, so this build must not"
            " downgrade it. Deploy the newer build instead."
        )
    # The words name the release that wrote the lowest version registered here and the last one
    # that upgrades everything older; removing more leading steps means rewriting them.
    if migrations and from_version < min(to_version, *migrations):
        raise MigrationError(
            "This data is from before CORSIA 0.4.1, and this version can’t upgrade it."
            " Your data wasn’t changed. Install CORSIA 0.5.3 from"
            " https://github.com/cebertowicz/corsia/releases/tag/v0.5.3, start it once, then update."
        )
    steps = []
    version = from_version
    while version < to_version:
        if version not in migrations:
            raise MigrationError(
                f"no migration registered from schema version {version};"
                f" cannot reach {to_version} from {from_version}."
                " The database was not modified."
            )
        steps.append(version)
        version += 1
    return steps
