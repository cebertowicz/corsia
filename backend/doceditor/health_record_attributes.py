"""Allowlisted fields for document health outcome events."""


def attributes(id_attr, enum_attr, numeric_attr):
    return {
        "document.side_run.ended": {
            "run_id": id_attr(), "task_id": id_attr(), "started_by": enum_attr("person", "agent"),
            "how": enum_attr("clean", "out_of_time", "usage_limit", "failed", "interrupted", "not_started",
                             "withdrawn"),
            "minutes_claimed": numeric_attr(),
            "wrapped_up": enum_attr("true", "false"),
        },
        "document.comment.received": {
            "comment_id": id_attr(), "task_id": id_attr(), "from": enum_attr("person", "agent"),
        },
        "document.comment.answered": {
            "comment_id": id_attr(), "task_id": id_attr(), "from": enum_attr("person", "agent"),
            "minutes_waited": numeric_attr(), "within_hour": enum_attr("true", "false"),
        },
    }
