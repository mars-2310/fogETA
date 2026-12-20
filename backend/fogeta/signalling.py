"""Which parts of a route have automatic block signalling.

It matters in fog: the speed rules differ by signalling system (see engine.py).
Only stretches with a published source are listed. Everywhere else is treated as
absolute block, so automatic sections missing from this list are forecast too fast.

- Ghaziabad to Pt. Deen Dayal Upadhyaya, 762 km, fully automatic: Ministry of
  Railways, https://pib.gov.in/PressReleseDetailm.aspx?PRID=1888808
- Kanpur to Lucknow: https://railzi.com/stories/delhi-howrah-160-kmph-mission-raftaar
  (a news site, not confirmed with an official source)
"""
from __future__ import annotations

# (station, station, track km between them). The distance tells a train on this
# line from one that calls at both stations but goes another way round.
AUTOMATIC = (
    ("GZB", "ALJN", 106.0), ("ALJN", "TDL", 78.3), ("TDL", "ETW", 91.8), ("ETW", "CNB", 139.4),
    ("CNB", "PRYJ", 194.6), ("PRYJ", "MZP", 89.5), ("MZP", "DDU", 63.2),
    ("CNB", "MKG", 67.3),  # Manak Nagar, just before the lines to Lucknow (LKO) and Lucknow Jn (LJN) split
)
TOLERANCE = 0.05


def automatic_hops(points) -> list[bool]:
    """For each hop points[i] -> points[i+1], whether it is automatic block."""
    at = {p.code: i for i, p in enumerate(points)}
    hops = [False] * (len(points) - 1)
    for a, b, km in AUTOMATIC:
        if a in at and b in at:
            i, j = sorted((at[a], at[b]))
            if abs(points[j].km - points[i].km - km) <= km * TOLERANCE:
                hops[i:j] = [True] * (j - i)
    return hops
