"""Console output that never fails because of the text."""

import sys


def make_output_safe():
    """Print any character, also into a file or pipe.

    Windows gives redirected output the ANSI code page, where printing an emoji
    or a Chinese title raises UnicodeEncodeError and aborts the caller.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
