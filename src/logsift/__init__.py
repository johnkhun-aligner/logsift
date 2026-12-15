"""logsift: filter and summarise structured logs from the terminal."""

__version__ = "0.1.0"

from .query import QuerySyntaxError, compile_query  # noqa: E402

__all__ = ["QuerySyntaxError", "compile_query", "__version__"]
