"""RAM Health without a console window (Windows: pythonw.exe runs .pyw files). The sign-in entry that
`ram_health.cmd install` adds starts this file."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

from ramhealth import server  # noqa: E402

server.main()
