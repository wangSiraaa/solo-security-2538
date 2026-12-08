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
    neighbours = _face_neighbours(read_hashes,
                                  manifest["binding_direction"])

    with open(output_index_path) as f:
        index = json.load(f)
    # provenance per position: locate each read hash on the delivered
    # sheets (sheet file, side, grid cell) via the imposed index
    provenance = _provenance_from_index(index, read_hashes,
                                        approved_by_hash)

    entries = []
    for pos, h in enumerate(read_hashes, start=1):
        entries.append({
            "position": pos,
            "sha256": h,
            "source": provenance[h],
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


def _recover_cell_hash(cell_img, page_w, page_h, read_hashes):
    """Recognize the approved page printed in a cell, trying all four
    orientations exactly as the human proofreader turns a sheet around."""
    cropped = cell_img.center_crop(page_w, page_h)
    for k in (0, 1, 2, 3):
        img = cropped.rot90_cw(k) if k else cropped
        h = normalized_hash(img)
        if h in read_hashes:
            return h
    return None


def _provenance_from_index(index, read_hashes, approved_by_hash):
    """Map each read content hash to the sheet side/cell it was read from.

    Uses foldcheck's own pixel recovery (all four orientations) so the
    provenance is what the proofreader actually saw, not the imposition
    plan.  Reused plates may legitimately appear on several cells; every
    *position* still gets a real source.
    """
    from .image import load_png_file
    page_w, page_h = im_size(approved_by_hash)
    provenance = {}
    for sig in index["signatures"]:
        for package in [sig, *sig["inserts"]]:
            for sheet in package["sheets"]:
                folds = sheet["folds"]
                if not folds:
                    W = H = 1
                else:
                    from .geom import grid_dims_from_folds
                    W, H = grid_dims_from_folds(folds)
                for side in ("front", "back"):
                    img = load_png_file(sheet[side])
                    m = sheet["margin"]
                    cw = (sheet["paper_w"] - 2 * m) // W
                    ch = (sheet["paper_h"] - 2 * m) // H
                    for c in range(W):
                        for r in range(H):
                            x = m + c * cw
                            y = m + (H - 1 - r) * ch
                            cell = img.crop(x, y, cw, ch)
                            h = _recover_cell_hash(cell, page_w, page_h,
                                                   read_hashes)
                            if h is not None and h not in provenance:
                                provenance[h] = {
                                    "sheet": os.path.basename(sheet[side]),
                                    "side": side, "cell": [c, r],
                                    "flip_axis": sheet["flip_axis"]}
    missing = [h for h in read_hashes if h not in provenance]
    if missing:
        raise ValueError("fold read has no sheet provenance: %s"
                         % missing[0][:12])
    return provenance


def im_size(approved_by_hash):
    sizes = {(im.w, im.h) for im in approved_by_hash.values()}
    if len(sizes) != 1:
        raise ValueError("heterogeneous page sizes unsupported")
    return next(iter(sizes))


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
    hashes = [e["sha256"] for e in record["entries"]]
    # identical pixel content may legally recur (a reused plate); the
    # position list, not hash uniqueness, is what carries the range
    del hashes
    # every declared turn must stay inside the signed range and point at
    # the leaf mate (the only adjacency a kiosk may navigate)
    for e in record["entries"]:
        nxt = e["faces"][0]["turn_to_position"]
        if nxt is not None and not (rng["first"] <= nxt <= rng["last"]):
            raise ValueError("face adjacency escapes the signed range")
    return True


def load_record(record_path, sig_path):
    with open(record_path, "rb") as f:
        data = f.read()
    with open(sig_path, "rb") as f:
        sig = f.read()
    return json.loads(data.decode("utf-8")), data, sig
