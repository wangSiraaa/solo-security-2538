"""The remote lending kiosk: shelf a verified binding, then serve faces.

The kiosk holds only public keys (proofing bench, library auditor), the
signed binding records it has shelved, and the page images those records
name.  It never sees the editor's or the auditor's private state.

A face is served only when :func:`licensing.decide` authorizes that exact
position for the teacher, classroom use and terminal format at that
moment.  Crucially the kiosk renders *only authorized faces*:

* the layer stack for an opening contains no pixels for a neighbour face
  the holder cannot read (no hidden layer, no off-canvas sprite),
* an export (legacy v1 packet or face-aware v2 packet) contains only
  rendered permitted pages plus a signed manifest of their hashes,
* turning a leaf to an unauthorized neighbour returns a denial, not the
  adjacent image.

Two packet formats are emitted:

* ``v1`` -- yesterday's page format: flat ordered page parts + a plain
  hash manifest the legacy kiosk already understands,
* ``v2`` -- face-aware: per-leaf faces with the signed adjacency table.
"""

import hashlib
import json
import os

from . import keys, licensing, shelf as shelf_mod
from .image import normalized_hash, png_encode, save_png_file
from .pdf import write_pdf


class KioskError(Exception):
    pass


class Kiosk:
    def __init__(self, root, bench_pub, auditor_pub, operator_priv,
                 operator_pub):
        self.root = root
        self.bench_pub = bench_pub
        self.auditor_pub = auditor_pub
        self.operator_priv = operator_priv
        self._operator_pub = operator_pub
        self.records = {}        # record_id -> record
        self.content = {}        # sha256 -> Img
        self.audit_log = []
        os.makedirs(root, exist_ok=True)

    # ------------------------------------------------------------ shelving
    def shelf(self, record, record_sig, images_by_hash):
        """Verify and put one binding run on the shelf.

        images_by_hash: {sha256: Img} for every content hash the record
        names; a missing or mismatching image blocks shelving.
        """
        shelf_mod.verify_binding_record(record, record_sig, self.bench_pub)
        named = {e["sha256"] for e in record["entries"]}
        missing = named - set(images_by_hash)
        if missing:
            raise KioskError("shelving refused: missing page image %s"
                             % next(iter(missing))[:12])
        for h in named:
            if normalized_hash(images_by_hash[h]) != h:
                raise KioskError("shelving refused: image does not hash to "
                                 "its signed content id")
        rid = record["record_id"]
        self.records[rid] = record
        self.content.update(images_by_hash)
        self._log("shelf", rid, range=[record["range"]["first"],
                                       record["range"]["last"]])
        return rid

    def reshelf_with_record(self, record, record_sig):
        """Re-verify an updated record against already-stored images."""
        return self.shelf(record, record_sig, self.content)

    # ------------------------------------------------------------- reading
    def _entry(self, rid, position):
        record = self.records[rid]
        for e in record["entries"]:
            if e["position"] == position:
                return record, e
        raise KioskError("position %d not in record %s" % (position, rid))

    def read_face(self, rid, licence, licence_sig, position, *, now,
                  classroom_use, terminal_format):
        """Authorize and return one rendered face, or a denial record."""
        licensing.verify_licence(licence, licence_sig, self.auditor_pub)
        record = self.records[rid]
        allowed, reason = licensing.decide(
            licence, now, position, classroom_use, terminal_format,
            record["range"])
        if not allowed:
            self._log("deny", rid, position=position,
                      teacher=licence["teacher"], reason=reason)
            return {"allowed": False, "position": position, "reason": reason,
                    "image": None}
        _, entry = self._entry(rid, position)
        img = self.content[entry["sha256"]]
        self._log("read", rid, position=position,
                  teacher=licence["teacher"], sha256=entry["sha256"][:12])
        return {"allowed": True, "position": position,
                "sha256": entry["sha256"], "image": img,
                "source": entry["source"]}

    def turn_leaf(self, rid, licence, licence_sig, position, **kw):
        """Turn from a face to its physical leaf neighbour.

        The neighbour comes from the signed adjacency table, and it is
        authorized independently: an unapproved adjacent face is a denial,
        never the image.
        """
        record, entry = self._entry(rid, position)
        nxt = entry["faces"][0]["turn_to_position"]
        if nxt is None:
            return {"allowed": False, "position": None,
                    "reason": "no neighbour face (end of the bound range)"}
        return self.read_face(rid, licence, licence_sig, nxt, **kw)

    def render_opening(self, rid, licence, licence_sig, left, right, *,
                       now, classroom_use, terminal_format):
        """Render an opening as a layer stack.  Unauthorized faces are
        absent from the stack rather than blanked-but-present."""
        layers = []
        for slot, pos in (("left", left), ("right", right)):
            face = self.read_face(rid, licence, licence_sig, pos, now=now,
                                  classroom_use=classroom_use,
                                  terminal_format=terminal_format)
            layers.append({"slot": slot, "position": pos,
                           "allowed": face["allowed"],
                           "image": face["image"] if face["allowed"] else None,
                           "reason": None if face["allowed"]
                           else face["reason"]})
        return layers

    # ------------------------------------------------------------ exporting
    def export_packet(self, rid, licence, licence_sig, *, now,
                      classroom_use, terminal_format, out_dir):
        """Export every currently permitted face in the licence's format.

        The packet's manifest lists exactly the rendered hashes, so the
        recipient can prove no extra face was packed (layer, attachment or
        turn target).
        """
        licensing.verify_licence(licence, licence_sig, self.auditor_pub)
        record = self.records[rid]
        allowed_positions = sorted(
            p for p in range(record["range"]["first"],
                             record["range"]["last"] + 1)
            if licensing.decide(licence, now, p, classroom_use,
                                terminal_format, record["range"])[0])
        os.makedirs(out_dir, exist_ok=True)
        pages = []
        manifest_entries = []
        for pos in allowed_positions:
            face = self.read_face(rid, licence, licence_sig, pos, now=now,
                                  classroom_use=classroom_use,
                                  terminal_format=terminal_format)
            if not face["allowed"]:
                continue
            img = face["image"]
            pages.append(img)
            manifest_entries.append({
                "position": pos, "sha256": face["sha256"],
                "source": face["source"]})
            save_png_file(img, os.path.join(out_dir, "face-%02d.png" % pos))

        packet_manifest = {
            "profile": "kiosk-packet/%s" % terminal_format,
            "record_id": rid,
            "binding_manifest_sha256": record["manifest_sha256"],
            "fold_evidence": record["fold_evidence"],
            "teacher": licence["teacher"],
            "classroom_use": classroom_use,
            "issued_at": now,
            "terminal_format": terminal_format,
            "face_count": len(manifest_entries),
            "faces": manifest_entries,
        }
        if terminal_format == "v2":
            # face-aware packet carries the signed adjacency table, but
            # only entries whose faces are permitted appear
            adj = {e["position"]: e["faces"][0]["turn_to_position"]
                   for e in record["entries"]
                   if e["position"] in allowed_positions}
            packet_manifest["adjacency"] = adj
        data = json.dumps(packet_manifest, ensure_ascii=False,
                          sort_keys=True, separators=(",", ":")).encode()
        with open(os.path.join(out_dir, "packet.json"), "wb") as f:
            f.write(data)
        sig = keys.sign(self.operator_priv, data)
        with open(os.path.join(out_dir, "packet.sig"), "wb") as f:
            f.write(sig)
        if pages:
            write_pdf(os.path.join(out_dir, "lesson.pdf"), pages)
        self._log("export", rid, faces=allowed_positions,
                  teacher=licence["teacher"], format=terminal_format)
        return packet_manifest

    def verify_export(self, out_dir, operator_pub=None):
        """Independent re-check of an exported packet against its images
        and the kiosk operator's key: proves no face beyond the manifest."""
        pub = operator_pub or self._operator_pub
        with open(os.path.join(out_dir, "packet.json"), "rb") as f:
            data = f.read()
        with open(os.path.join(out_dir, "packet.sig"), "rb") as f:
            sig = f.read()
        if not keys.verify(pub, data, sig):
            raise KioskError("export packet signature does not verify")
        packet = json.loads(data.decode())
        # every declared face file must hash to its manifest entry, and no
        # other face file may exist in the packet directory
        declared = {"face-%02d.png" % e["position"] for e in packet["faces"]}
        on_disk = {n for n in os.listdir(out_dir) if n.startswith("face-")}
        if on_disk != declared:
            raise KioskError("export carries undeclared faces: %s"
                             % sorted(on_disk ^ declared))
        from .image import load_png_file
        for e in packet["faces"]:
            h = normalized_hash(load_png_file(
                os.path.join(out_dir, "face-%02d.png" % e["position"])))
            if h != e["sha256"]:
                raise KioskError("exported face %d hash mismatch"
                                 % e["position"])
        return True

    def _log(self, event, rid, **detail):
        self.audit_log.append({"event": event, "record": rid, **detail})

    def export_audit_log(self, path):
        with open(path, "w") as f:
            for row in self.audit_log:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
