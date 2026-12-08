"""Shelf records: the binding run a remote lending kiosk shelves.

The proofing bench folds the *real* press sheets (see :mod:`foldcheck`)
and turns what it physically read into a *binding record*: the verifiable
page range of one concrete binding run.  Every entry keeps

* ``position``   -- the reading position inside this binding (1-based),
* ``sha256``     -- normalized pixel hash of the page actually standing
                    upright there (the page's content identity),
* ``source``     -- which delivered sheet / side / cell the pixels came
                    from, and how the proofreader rotated them upright,
* ``faces``      -- the two leaf faces the position belongs to, with the
                    neighbour position reached by turning that leaf
                    (the physical adjacency the kiosk may navigate).

The record is canonicalized and signed (Ed25519) by the proofing bench,
so the kiosk can prove it shelves a genuine fold-read range rather than a
re-arrangement.  The *fold evidence* (contract id, fold report hash,
reading-order hash) is part of the signed bytes: changing only how the
sheets were folded invalidates the record without touching any page.
"""

import hashlib
import json
import os

from . import foldcheck, keys, manifest as manifest_mod
from .image import normalized_hash

PROFILE = "binding-record/1"


def canonical_bytes(record):
    return json.dumps(record, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def record_sha256(record):
    return hashlib.sha256(canonical_bytes(record)).hexdigest()


def _face_neighbours(read_hashes, direction):
    """(position, neighbour) per face as the reader turns leaves.

    Positions come in leaf order: a leaf shows positions 2k-1 then 2k as
    it is turned; turning it again exposes the next leaf's first face.
    The neighbour of a face is the other face reachable by one turn.
    """
    n = len(read_hashes)
    neighbours = {}
    for k in range(0, n - 1, 2):
        p, q = k + 1, k + 2
        neighbours[p] = q
        neighbours[q] = p
    if n % 2:
        neighbours[n] = None  # last odd page: nothing across the leaf
    return neighbours


def build_binding_record(output_index_path, contract, manifest,
                         approved_by_hash, bench_priv, out_dir,
                         record_id=None):
    """Fold the delivered sheets and package the physically read range.

    Returns (record, record_bytes, signature, fold_report).  The record is
    only produced when the fold reads the signed manifest order; a run that
    folds to another reading order is refused rather than recorded.
    """
    report = foldcheck.fold_and_read(output_index_path, contract, manifest,
                                     approved_by_hash, out_dir)
    if not report["order_matches_manifest"]:
        raise ValueError(
            "refusing to shelf a binding whose fold read %r does not match "
            "the signed manifest (insert mismatch: %r)"
            % (contract["id"], report.get("insert_placement_mismatch")))

    with open(os.path.join(out_dir, "reading_order.json")) as f:
        reading = json.load(f)
    read_hashes = reading["positions"]
    # provenance is produced by the physical fold itself (each leaf carries
    # its delivered-side source through every fold), not re-derived here
    read_sources = report["read_sources"]
    if len(read_sources) != len(read_hashes):
        raise ValueError("fold evidence lacks one provenance entry per face")
    neighbours = _face_neighbours(read_hashes,
                                  manifest["binding_direction"])

    entries = []
    for pos, (h, source) in enumerate(zip(read_hashes, read_sources),
                                      start=1):
        entries.append({
            "position": pos,
            "sha256": h,
            "source": source,
            "faces": [{
                "face": "recto" if pos % 2 else "verso",
                "leaf": (pos + 1) // 2,
                "turn_to_position": neighbours.get(pos),
            }],
        })

    fold_report_hash = hashlib.sha256(
        json.dumps(report, sort_keys=True,
                   separators=(",", ":")).encode()).hexdigest()
    reading_order_hash = hashlib.sha256(
        json.dumps(read_hashes, separators=(",", ":")).encode()).hexdigest()
    record = {
        "profile": PROFILE,
        "record_id": record_id or ("binding-%s-ed%s-%s" % (
            manifest["job"], manifest["edition"], contract["id"])),
        "job": manifest["job"],
        "edition": manifest["edition"],
        "binding_direction": manifest["binding_direction"],
        "contract": contract["id"],
        "range": {"first": 1, "last": len(read_hashes),
                  "positions": len(read_hashes)},
        "fold_evidence": {
            "fold_report_sha256": fold_report_hash,
            "reading_order_sha256": reading_order_hash,
            "order_matches_manifest": True,
        },
        "manifest_sha256": manifest_mod.manifest_sha256(
            manifest_mod.canonical_bytes(manifest)),
        "entries": entries,
    }
    data = canonical_bytes(record)
    sig = keys.sign(bench_priv, data)
    sig_path = os.path.join(out_dir, "binding_record.sig")
    with open(os.path.join(out_dir, "binding_record.json"), "wb") as f:
        f.write(data)
    with open(sig_path, "wb") as f:
        f.write(sig)
    return record, data, sig, report


def verify_binding_record(record, signature, bench_pub):
    """Authenticate the record and check its internal range/adjacency."""
    if record.get("profile") != PROFILE:
        raise ValueError("not a binding record")
    if not keys.verify(bench_pub, canonical_bytes(record), signature):
        raise ValueError("binding record signature does not verify")
    positions = [e["position"] for e in record["entries"]]
    rng = record["range"]
    if positions != list(range(rng["first"], rng["last"] + 1)):
        raise ValueError("binding record has a non-contiguous page range")
    if len(positions) != rng["positions"]:
        raise ValueError("binding record range count inconsistent")
    # identical pixel content may legally recur (a reused plate); the
    # position list, not hash uniqueness, is what carries the range.
    # Every declared turn must stay inside the signed range and name the
    # leaf mate (the only adjacency a kiosk may navigate).
    mate = {p: (p + 1 if p % 2 else p - 1)
            for p in range(rng["first"], rng["last"] + 1)}
    if rng["last"] % 2:
        mate[rng["last"]] = None
    for e in record["entries"]:
        nxt = e["faces"][0]["turn_to_position"]
        if nxt != mate[e["position"]]:
            raise ValueError(
                "position %d adjacency %r is not its leaf mate %r"
                % (e["position"], nxt, mate[e["position"]]))
    return True


def load_record(record_path, sig_path):
    with open(record_path, "rb") as f:
        data = f.read()
    with open(sig_path, "rb") as f:
        sig = f.read()
    return json.loads(data.decode("utf-8")), data, sig
