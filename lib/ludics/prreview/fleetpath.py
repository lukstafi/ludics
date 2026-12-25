"""Where this checkout's ``fleet-worker.sh`` is, for the ``pr-review.sh`` modules that run it or load
its configuration.

A module of its own, with no import of this package: ``fleetworker`` loads ``measurement.py`` on
every call, so whatever that module imports for this path is an input of every launcher section.
"""

from pathlib import Path


def fleet_worker_path() -> Path:
    return Path(__file__).resolve().parents[3] / "issue-wave" / "scripts" / "fleet-worker.sh"
