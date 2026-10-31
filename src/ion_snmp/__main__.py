"""The handler that snmpd starts: ``ion-snmp [--log-file PATH] [--log-level LEVEL] CONFIG``.

In snmpd.conf:

    pass_persist .1.3.6.1.4.1.32473.1 /usr/local/bin/ion-snmp /etc/ion-snmp/ion-snmp.conf

snmpd reads the answers on the handler's stdout and gives the handler's stderr the same pipe, so a line written to
stderr would land in the middle of an answer. The handler logs to syslog instead, or to the file that --log-file
names. Once it is set up, it keeps a copy of stdout for the answers alone and points its stdout and stderr at
/dev/null, so that no print, warning or message from a library or from the interpreter can reach snmpd.
"""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import sys
import threading
from types import TracebackType
from typing import TextIO

from . import __version__
from .config import ConfigError, load_config

_LOGGER = logging.getLogger("ion_snmp")

# The exit status for a bad command line or configuration file; argparse exits with it for a bad command line.
EXIT_USAGE = 2

_SYSLOG_SOCKETS = ("/dev/log", "/var/run/syslog")  # Linux, macOS
_LOG_LEVELS = ("debug", "info", "warning", "error")


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="ion-snmp", description="Answer snmpd's pass_persist requests with readings from iON devices."
    )
    parser.add_argument("config", help="the configuration file, with [agent], [relay N] and [hanblue N] sections")
    parser.add_argument("--log-file", metavar="PATH", help="log to this file instead of syslog")
    parser.add_argument(
        "--log-level", choices=_LOG_LEVELS, default="info", help="the least important messages to log (default: info)"
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser.parse_args(argv)


def _stderr_is_safe() -> bool:
    """Whether a message on stderr stays out of snmpd's answers: stderr is a terminal, or another file than stdout."""
    try:
        if os.isatty(2):
            return True
        out, err = os.fstat(1), os.fstat(2)
    except OSError:
        return False
    return (out.st_dev, out.st_ino) != (err.st_dev, err.st_ino)


def _syslog_handler() -> logging.Handler:
    local = next((path for path in _SYSLOG_SOCKETS if os.path.exists(path)), None)
    handler = logging.handlers.SysLogHandler(
        local or ("localhost", logging.handlers.SYSLOG_UDP_PORT), facility=logging.handlers.SysLogHandler.LOG_DAEMON
    )
    handler.ident = f"ion-snmp[{os.getpid()}]: "
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    return handler


def _file_handler(path: str) -> logging.Handler:
    handler = logging.handlers.WatchedFileHandler(path, encoding="utf-8")  # opens the file again after logrotate
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    return handler


def _set_up_logging(log_file: str | None, level: str) -> str | None:
    """Log to syslog, or to `log_file`. If `log_file` can't be written, logs to syslog and returns the problem."""
    problem = None
    try:
        handler = _file_handler(log_file) if log_file else _syslog_handler()
    except OSError as exc:
        handler = _syslog_handler()
        problem = f"Can't write the log file {log_file}: {exc.strerror or exc}"
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(level.upper())
    if level != "debug":
        for chatty in ("httpx", "httpcore"):  # httpx logs every request at INFO
            logging.getLogger(chatty).setLevel(logging.WARNING)
    logging.captureWarnings(True)  # warnings go to the log, not to stderr
    return problem


def _keep_stdout_for_answers() -> TextIO:
    """A stream on stdout for the answers alone. Points file descriptors 1 and 2 at /dev/null, so that nothing else
    written to stdout or stderr, by Python code or by a C library, reaches snmpd."""
    sys.stdout.flush()
    sys.stderr.flush()
    answers = os.fdopen(os.dup(1), "w", encoding="utf-8", errors="replace", newline="\n")
    devnull = os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(devnull, 1)
        os.dup2(devnull, 2)
    finally:
        os.close(devnull)
    return answers


def _log_uncaught_errors() -> None:
    """Log the errors that Python would print on stderr, which no longer leads anywhere."""

    def in_main_thread(kind: type[BaseException], error: BaseException, trace: TracebackType | None) -> None:
        _LOGGER.critical("Stopped by an unexpected error", exc_info=(kind, error, trace))

    def in_other_thread(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is SystemExit:
            return
        thread = args.thread.name if args.thread is not None else "a thread"
        error = (args.exc_type, args.exc_value, args.exc_traceback)
        _LOGGER.error("The thread %r stopped on an unexpected error", thread, exc_info=error)

    sys.excepthook = in_main_thread
    threading.excepthook = in_other_thread


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def main(argv: list[str] | None = None) -> int:
    stderr_is_safe = _stderr_is_safe()
    args = _arguments(argv)
    problem = _set_up_logging(args.log_file, args.log_level)
    try:
        if problem:
            raise ConfigError(problem)
        config = load_config(args.config)
    except ConfigError as exc:
        _LOGGER.error("%s", exc)
        if stderr_is_safe:
            print(f"ion-snmp: {exc}", file=sys.stderr)
        return EXIT_USAGE

    answers = _keep_stdout_for_answers()
    _log_uncaught_errors()
    # Imported only now, so that nothing the HTTP libraries write while they load can reach snmpd.
    from .passpersist import serve
    from .reader import Reader

    # A SET's value can hold any bytes: read the requests as UTF-8, and replace what isn't.
    requests = open(0, encoding="utf-8", errors="replace", closefd=False)
    reader = Reader(config)
    reader.start()
    _LOGGER.info("Started for %s and %s", _count(len(config.relays), "relay"), _count(len(config.hanblues), "HANblue"))
    try:
        serve(reader.view, requests, answers)
        _LOGGER.info("snmpd closed the pipe: stopping")
    except BrokenPipeError:
        _LOGGER.info("snmpd stopped reading the answers: stopping")
    except KeyboardInterrupt:
        return 130
    finally:
        reader.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
