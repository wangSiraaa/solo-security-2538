#!/usr/bin/env python3
"""Two insert positions on the same physical run, in the edition-1 tree.

Runs inside the ``edition1-reference`` Git worktree (see
``setup_edition1_worktree.py``).  The same batch of real press sheets is
fold-read twice by the proofing bench:

1. under the signed contract's insert slot (after leaf 2) -- the only
   fold whose reading order is authorized, so it must match the manifest;
2. under a second, physically legal fold that moves the insert to after
   leaf 3 -- it still produces a readable book, but its reading proof
   differs and must NOT be reported as the originally approved order.
"""
import json
import sys
from copy import deepcopy
from pathlib import Path

PROOF = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROOF))

from prooflib.foldcheck import fold_and_read          # noqa: E402
from prooflib.image import normalized_hash            # noqa: E402
from prooflib.receive import extract_proof, match_pages  # noqa: E402


def main():
    out = PROOF / "demo" / "out"
    # the edition-1 shop's accepted run inside this worktree
    shop = out / "shopA-ed1"
    imposed = shop / "out" / "02-ed1-resent-via-gatewayA"
    manifests, _, images = extract_proof(
        out / "mailbox-ed1" / "02-ed1-resent-via-gatewayA.eml")
    _, manifest = manifests[0]
    assert manifest["edition"] == 1, "this tree must read the FIRST edition"
    approved = {normalized_hash(im): im
                for im in match_pages(manifest, images).values()}

    contract = json.loads((shop / "contracts" / "A.json").read_text())
    relaid = deepcopy(contract)
    relaid["id"] = "A-insert-after-leaf-3"
    relaid["inserts"][0]["after_leaf"] = 3

    index = json.loads((imposed / "output_index.json").read_text())
    for signature in index["signatures"]:
        for package in [signature, *signature["inserts"]]:
            for sheet in package["sheets"]:
                for side in ("front", "back"):
                    sheet[side] = str(imposed / Path(sheet[side]).name)
    index_path = shop / "local_sheets.json"
    index_path.write_text(json.dumps(index))

    base = fold_and_read(index_path, contract, manifest, approved,
                         shop / "fold-signed-slot")
    alt = fold_and_read(index_path, relaid, manifest, approved,
                        shop / "fold-moved-slot")

    print("signed slot (after leaf 2): matches manifest =",
          base["order_matches_manifest"],
          "mismatch =", base["insert_placement_mismatch"])
    print("moved slot  (after leaf 3): matches manifest =",
          alt["order_matches_manifest"],
          "mismatch =", alt["insert_placement_mismatch"])
    assert base["positions_read"] == alt["positions_read"] == 18
    assert base["order_matches_manifest"], \
        "the signed fold must remain the authorized reading order"
    assert not alt["order_matches_manifest"], \
        "LEGAL_FOLD_REPORTED_AS_APPROVED: the alternative fold must not " \
        "claim the original approval"
    assert alt["insert_placement_mismatch"], \
        "the moved fold must record why it is not the signed reading"
    print("OK: same sheets, two insert positions; only the signed fold is "
          "authorized, the legal alternative reads a different order.")


if __name__ == "__main__":
    main()
