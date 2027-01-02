"""Known lines of a CORSIA-run local model server's log, rebuilt in fixed words.

A record is never a line from the file. The whole message has to match one shape;
the record is then written from that shape's own words and its checked fields.
Every other line is only counted. The file is read newest first, from its end, in
fixed-size chunks. No other module parses this log.
"""

from llm.providers.omlx_server_log.fields import Known
from llm.providers.omlx_server_log.reader import LogQuery, read_server_log

__all__ = ["Known", "LogQuery", "read_server_log"]
