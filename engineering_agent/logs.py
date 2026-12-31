"""Error log: printed to the terminal and kept in memory for the page. Logging never stops the app."""
import logging
from collections import deque

recent = deque(maxlen=50)


class _Keep(logging.Handler):
    def emit(self, record):
        error = record.exc_info[1] if record.exc_info else None
        recent.append(record.getMessage() + (f": {type(error).__name__}" if error else ""))


log = logging.getLogger("engineering_agent")
log.addHandler(logging.StreamHandler())
log.addHandler(_Keep())
