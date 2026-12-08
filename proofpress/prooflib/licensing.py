"""Teacher licences and the authorization decisions a kiosk may make.

A *licence* is signed by the library's auditor and binds

* ``teacher``        -- the holder,
* ``classroom_use``  -- the classroom purpose the pages may serve,
* ``grants``         -- which reading positions the holder may see
                        ("public" = the public lesson faces; extra scopes
                        can add an *extended* range),
* ``format``         -- the page format the holder's terminal can read
                        (``v1`` for yesterday's legacy kiosk, ``v2`` for
                        the current face-aware terminal),
* ``not_before`` / ``not_after`` -- validity window (ISO timestamps),
* optional ``extension`` -- a temporary widening with its own withdraw
                        time; withdrawing it at noon narrows the same
                        licence without reissuing the public grant.

Every decision is evaluated at an explicit "now" so the drill is
deterministic and the effect of withdrawing an in-flight extension is
observable.
"""

import hashlib
import json

from . import keys

PROFILE = "teacher-licence/1"

PUBLIC_SCOPE = "public-lesson-faces"
EXTENDED_SCOPE = "extended-classroom-review"


def canonical_bytes(licence):
    return json.dumps(licence, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def issue_licence(auditor_priv, teacher, classroom_use, public_positions,
                  format_name, not_before, not_after,
                  extension=None, licence_id=None):
    """Create and sign a teacher licence.

    public_positions: the positions the public lesson needs (always
    granted).  extension: {"positions": [...], "withdraw_at": ts} for a
    temporary widened grant that can be pulled back at noon.
    """
    grants = [{"scope": PUBLIC_SCOPE, "positions": sorted(public_positions)}]
    if extension:
        grants.append({
            "scope": EXTENDED_SCOPE,
            "positions": sorted(extension["positions"]),
            "withdraw_at": extension["withdraw_at"],
        })
    licence = {
        "profile": PROFILE,
        "licence_id": licence_id or ("licence-%s" % teacher),
        "teacher": teacher,
        "classroom_use": classroom_use,
        "format": format_name,
        "not_before": not_before,
        "not_after": not_after,
        "grants": grants,
    }
    sig = keys.sign(auditor_priv, canonical_bytes(licence))
    return licence, sig


def verify_licence(licence, signature, auditor_pub):
    if licence.get("profile") != PROFILE:
        raise ValueError("not a teacher licence")
    if not keys.verify(auditor_pub, canonical_bytes(licence), signature):
        raise ValueError("teacher licence signature does not verify")
    return True


def _parse(ts):
    return ts  # ISO strings compare lexicographically in the fixed UTC
    # "Z" form used throughout this system


def active_grants(licence, now):
    """Return the scopes live at ``now`` (window open, extension not
    withdrawn).  Withdrawing the extension drops only its scope; the
    public grant is untouched."""
    if not (_parse(licence["not_before"]) <= now
            <= _parse(licence["not_after"])):
        return []
    live = []
    for g in licence["grants"]:
        if g["scope"] == EXTENDED_SCOPE and now >= g["withdraw_at"]:
            continue
        live.append(g)
    return live


def permitted_positions(licence, now):
    """The set of positions the holder may read at ``now``."""
    allowed = set()
    for g in active_grants(licence, now):
        allowed.update(g["positions"])
    return allowed


def extension_withdrawn_at(licence):
    for g in licence["grants"]:
        if g["scope"] == EXTENDED_SCOPE:
            return g["withdraw_at"]
    return None


def decide(licence, now, position, classroom_use, terminal_format,
           record_range):
    """Authorize one face read.  Returns (allowed, reason).

    A read is allowed only when the licence is live, the classroom use
    matches, the terminal can render the licence's format, the position
    lies inside the shelved binding's signed range, and a currently active
    grant names that exact position.  The neighbouring face is never
    implied by permission for one face.
    """
    if not (_parse(licence["not_before"]) <= now
            <= _parse(licence["not_after"])):
        return False, "licence outside its validity window"
    if licence["classroom_use"] != classroom_use:
        return False, "classroom use %r is not covered" % classroom_use
    if terminal_format not in _formats_served_by(licence["format"]):
        return False, ("terminal format %s cannot render licence format %s"
                       % (terminal_format, licence["format"]))
    if not (record_range["first"] <= position <= record_range["last"]):
        return False, "position %d outside the shelved signed range" % position
    if position not in permitted_positions(licence, now):
        return False, "no active grant names position %d" % position
    return True, "authorized"


def _formats_served_by(licence_format):
    # Terminals are backward compatible, not forward compatible: a v2
    # terminal renders legacy v1 pages, but a v1-only kiosk cannot render
    # the face-aware v2 format.  The set returned is therefore the
    # terminals that can safely serve a packet of ``licence_format``.
    return {"v1": {"v1", "v2"}, "v2": {"v2"}}[licence_format]


def licence_fingerprint(licence):
    return hashlib.sha256(canonical_bytes(licence)).hexdigest()[:16]
