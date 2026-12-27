#!/usr/bin/env python
"""Send a fixed request to the local Wingman session (Design 024)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from wingman import machine_state, session_control  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", choices=sorted(session_control.REQUESTS))
    args = parser.parse_args(argv)
    if machine_state.read()["state"] == machine_state.FREE:
        print("session-control: no Wingman session is running", file=sys.stderr)
        return 1
    try:
        response = session_control.request(args.request, allow_pending=args.request == "finish")
    except (OSError, ValueError) as exc:
        print(f"session-control: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(response), flush=True)
    return 0 if response.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
