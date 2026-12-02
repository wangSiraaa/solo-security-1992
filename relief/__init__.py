"""Disaster-recovery desk and cabinet post for the municipal relief warehouse drill.

The snapshot tool only proves file integrity.  This package turns a verified,
staged set of inventory files into an operational decision:

* :mod:`relief.recovery` -- the recovery desk reconciles staged stock, pickup
  ledger entries and receipts into a cabinet-opening packet (read-only with
  respect to the staged files).
* :mod:`relief.cabinet` -- the cabinet post runs a real local pickup against
  physical stock and keeps its own append-only history and tickets.
"""

__version__ = "1.0.0"
