"""Serve the console API over the saved real runs in tests/fixtures (for console.test.mjs). Prints the port, then
serves until stdin closes. Usage: python3 serve_fixtures.py [--target NAME]"""
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[3] / "core"))   # harness/core (this file: harness/targets/<t>/tests/console)
import console  # noqa: E402
import lint  # noqa: E402

name = sys.argv[sys.argv.index("--target") + 1] if "--target" in sys.argv else None
srv, con = console.serve(lint.find_target(name), 0, HERE / "fixtures", background=True)
print(srv.server_address[1], flush=True)
sys.stdin.read()
srv.shutdown()
