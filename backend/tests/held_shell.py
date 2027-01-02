"""The line that ends a shell a test holds in a loop, once the test process is gone."""
import os

#: Goes inside the loop. A cut-off run never reaches its own clean-up, and a loop that only stopped
#: would let the script go on, in a service script to a real ``launchctl``. So the shell is killed
#: outright: no exit trap, nothing after the loop. ``$$`` is the main shell even in a subshell, so
#: ``exit`` ends a subshell that outlives it.
END_WITH_TEST = f"kill -0 {os.getpid()} 2>/dev/null || {{ kill -9 $$; exit 1; }}"
