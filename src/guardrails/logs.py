"""Personal data out of the log output: a filter on the handlers that masks every record before it is written.

The service logs little on purpose (errors, the worker's job lines), but a log line may still carry a customer's
text: arq writes the arguments of a job (the reason of a handoff) and an exception message may quote the input.
The filter renders the message, masks it (src/guardrails/pii.py) and replaces the record's message, so the handler
writes only the masked text. It is put on the handlers, not on a logger: a logger's filter does not see the records
its children pass up.
"""

import logging

from .pii import mask_text


class MaskPersonalData(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:          # noqa: BLE001 - a broken format string: leave the record to the handler
            return True
        masked = mask_text(message)
        if masked != message or record.args:
            record.msg, record.args = masked, None
        if record.exc_info and not record.exc_text:
            record.exc_text = mask_text(logging.Formatter().formatException(record.exc_info))
        elif record.exc_text:
            record.exc_text = mask_text(record.exc_text)
        return True


def mask_logs(*logger_names: str) -> int:
    """Put the filter on every handler of the root logger and of the named loggers (once). -> handlers covered."""
    covered = 0
    for name in ("", *logger_names):
        for handler in logging.getLogger(name).handlers:
            if not any(isinstance(f, MaskPersonalData) for f in handler.filters):
                handler.addFilter(MaskPersonalData())
            covered += 1
    return covered
