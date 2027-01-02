"""Release traceback frames before leaving a native-resource lock."""

import traceback


def clear_exception_frames(error: BaseException) -> None:
    """Clear retained frames throughout an exception's reachable exception chain."""
    pending = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if current.__cause__ is not None:
            pending.append(current.__cause__)
        if current.__context__ is not None:
            pending.append(current.__context__)
        pending.extend(arg for arg in current.args if isinstance(arg, BaseException))
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
        traceback.clear_frames(current.__traceback__)
        current.__traceback__ = None
