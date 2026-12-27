"""Optional, bounded text-layer extraction from PDF responses on Linux."""

import os
import shutil
import subprocess

from papyrus.core.interfaces import EngineFailure


def available() -> bool:
    return bool(
        hasattr(os, "memfd_create") and shutil.which("pdftotext") and shutil.which("prlimit")
    )


def pdf_text(data: bytes, output_limit: int) -> str:
    """Keep untrusted input, converted text and parser errors off disk and out of logs."""
    parser, limiter = shutil.which("pdftotext"), shutil.which("prlimit")
    if (
        not parser
        or not limiter
        or not hasattr(os, "memfd_create")
        or not data.startswith(b"%PDF-")
    ):
        raise EngineFailure("unsupported")
    try:
        with os.fdopen(os.memfd_create("document"), "w+b") as output:
            # Limit the file in the child before it writes. A truncated table is not evidence.
            process = subprocess.run(
                [
                    limiter,
                    "--cpu=4",
                    "--as=536870912",
                    "--core=0",
                    f"--fsize={output_limit + 1}",
                    "--",
                    parser,
                    "-layout",
                    "-enc",
                    "UTF-8",
                    "-",
                    "-",
                ],
                input=data,
                stdout=output,
                stderr=subprocess.DEVNULL,
                cwd="/",
                env={"LANG": "C"},
                timeout=5,
                check=False,
            )
            if process.returncode or output.tell() > output_limit:
                raise EngineFailure("unsupported")
            output.seek(0)
            return output.read(output_limit).decode("utf-8")
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise EngineFailure("unsupported") from None
