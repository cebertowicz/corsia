"""Pure version-ladder planning, separate from migration execution and backups."""


#: What the person reads. The words name the release that wrote the lowest version this build
#: upgrades and the last release that upgrades everything older, so raising the lowest
#: registered step means rewriting them. The app's window has a button that opens the
#: release's page; a terminal prints its address.
DATA_TOO_OLD = "This data is from before CORSIA 0.4.1, and this version can’t upgrade it."
DATA_UNCHANGED = "Your data wasn’t changed."
UPGRADING_RELEASE = {"version": "0.5.3", "url": "https://github.com/cebertowicz/corsia/releases/tag/v0.5.3"}
TERMINAL_NEXT_STEP = (
    f"Install CORSIA {UPGRADING_RELEASE['version']} from {UPGRADING_RELEASE['url']}, start it once, then update."
)
_REPLACE_APP = f"Get CORSIA {UPGRADING_RELEASE['version']}, quit this app and replace it with that one."
APP_NEXT_STEP = f"{_REPLACE_APP} Open it once, then update."
APP_TAKEOVER_NEXT_STEP = f"{_REPLACE_APP} Open it, choose Take over, then update."


class MigrationError(RuntimeError):
    """A migration refused or failed; the database is unchanged."""


class DataTooOldError(MigrationError):
    """The data is older than the first step this build has. Its text is written for the person, in a terminal."""

    def __init__(self):
        super().__init__(f"{DATA_TOO_OLD} {DATA_UNCHANGED} {TERMINAL_NEXT_STEP}")


def refuse_data_too_old(from_version, to_version, migrations):
    """Refuse data below the lowest registered step. With no steps registered there is no floor."""
    if from_version < to_version and migrations and from_version < min(migrations):
        raise DataTooOldError


def plan_steps(from_version, to_version, migrations):
    """Return ordered source versions, refusing downgrade, data below the first step or a gap."""
    if from_version > to_version:
        raise MigrationError(
            f"database schema version {from_version} is newer than this build's"
            f" {to_version}; a newer CORSIA wrote it, so this build must not"
            " downgrade it. Deploy the newer build instead."
        )
    refuse_data_too_old(from_version, to_version, migrations)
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
