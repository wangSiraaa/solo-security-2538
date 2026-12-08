"""Library-school relay: the only link from an offline classroom.

The afternoon classroom cannot reach the main library directly.  A
library-school relay keeps contact with the auditor until class ends and
fetches legal pages for the classroom kiosk one face at a time.  The
classroom side may instead take a local copy of exactly the lesson's
permitted faces before going offline (see :class:`Kiosk.export_packet`).

Authorization is evaluated per request at the relay's current time:

* a request decided *before* an extension is withdrawn is granted and
  recorded as a lease; the delivered face stays valid for the lesson even
  after noon -- withdrawal cannot claw back a face already handed over,
* the withdrawal does cut every *later* request for an extended-only
  position, including the very next leaf turn under the same opening
  ("same appearance"), while public faces keep flowing,
* every lease is logged, so the auditor can reconstruct which in-flight
  promises were honoured and exactly when withdrawal bit.
"""

from . import licensing


class Relay:
    def __init__(self, kiosk, auditor_pub):
        self.kiosk = kiosk
        self.auditor_pub = auditor_pub
        self.now = None
        self.leases = []          # granted, immutable once recorded
        self.events = []

    def set_clock(self, now):
        self.now = now

    def fetch(self, rid, licence, licence_sig, position, *, classroom_use,
              terminal_format):
        """One relayed face fetch, authorized at the current clock time."""
        if self.now is None:
            raise RuntimeError("relay clock has not been set")
        result = self.kiosk.read_face(
            rid, licence, licence_sig, position, now=self.now,
            classroom_use=classroom_use,
            terminal_format=terminal_format)
        event = {"at": self.now, "position": position,
                 "teacher": licence["teacher"],
                 "allowed": result["allowed"],
                 "reason": result.get("reason")}
        self.events.append(event)
        if result["allowed"]:
            # an in-flight promise: once granted, the lease survives the
            # later withdrawal of the extension that justified it
            self.leases.append({
                "at": self.now, "position": position,
                "teacher": licence["teacher"],
                "sha256": result["sha256"],
                "classroom_use": classroom_use,
                "format": terminal_format,
                "extension_live_at_grant": bool(
                    licensing.active_grants(licence, self.now)) and any(
                    g["scope"] == licensing.EXTENDED_SCOPE
                    for g in licensing.active_grants(licence, self.now))})
        return result

    def lease_for(self, position, teacher):
        """A face already delivered may be re-shown offline from its lease."""
        for lease in reversed(self.leases):
            if lease["position"] == position and lease["teacher"] == teacher:
                return lease
        return None

    def withdrawal_boundary(self, licence):
        """The timestamp at which this licence's extension is withdrawn."""
        return licensing.extension_withdrawn_at(licence)

    def leases_before_and_after_withdrawal(self, licence):
        bound = self.withdrawal_boundary(licence)
        if bound is None:
            return list(self.leases), []
        before = [l for l in self.leases if l["at"] < bound]
        after = [l for l in self.leases if l["at"] >= bound]
        return before, after
