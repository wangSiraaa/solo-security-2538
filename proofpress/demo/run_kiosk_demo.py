#!/usr/bin/env python3
"""End-to-end drill for the remote lending-kiosk service.

It reuses the signed proof, imposed sheets and fold-reading machinery of
the press demo and adds, on top:

  P. proofing bench -> signed binding record (real fold-read page range,
     per-page source and leaf adjacency, fold evidence in the signed bytes)
  K. a remote kiosk shelves only verified records and serves faces strictly
     per teacher licence x classroom use x terminal format
  T. tampering only the fold evidence breaks the shelf record; swapping the
     teacher's licence (same shelf, same appearance) changes what is
     readable, proving the two inputs authorize independently
  C. an offline afternoon classroom served through a library-school relay,
     a temporary extended grant withdrawn at noon, and a legacy v1-only
     kiosk proving via export hashes that no extra face was ever given

Run:  python3 demo/run_kiosk_demo.py
"""
import json
import os
import shutil
import sys
from copy import deepcopy
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from prooflib import keys, kiosk as kiosk_mod, licensing, relay as relay_mod
from prooflib import shelf as shelf_mod
from prooflib.image import normalized_hash
from prooflib.receive import extract_proof, match_pages

ROOT = Path(__file__).resolve().parent
SAMPLE = ROOT / "out"
OUT = ROOT / "kiosk_out"

CHECKS = []


def check(name, cond, detail=""):
    CHECKS.append((name, bool(cond)))
    print("  [%s] %s%s" % ("OK" if cond else "FAIL", name,
                           (" -- " + detail) if detail else ""))
    if not cond:
        raise SystemExit("CHECK FAILED: %s %s" % (name, detail))


def section(t):
    print("\n" + "=" * 72 + "\n" + t + "\n" + "=" * 72)


# Lesson timeline (deterministic UTC clocks)
MORNING = "2026-12-08T09:00:00Z"
NOON = "2026-12-08T12:00:00Z"
AFTERNOON = "2026-12-08T14:00:00Z"
AFTERNOON_LATE = "2026-12-08T15:30:00Z"
WINDOW_END = "2026-12-08T18:00:00Z"
CLASS_USE = "grade-7-civics-lesson-12"

PUBLIC_FACES = list(range(1, 13))        # the public lesson, positions 1-12
EXTENDED_FACES = list(range(13, 19))     # temporary wider reading, 13-18


def main():
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)

    # -------------------------------------------------- keys (all local)
    keys_dir = OUT / "keys"
    bench_priv, bench_pub = str(keys_dir / "bench.pem"), str(keys_dir / "bench.pub")
    auditor_priv, auditor_pub = (str(keys_dir / "auditor.pem"),
                                 str(keys_dir / "auditor.pub"))
    op_priv, op_pub = str(keys_dir / "kiosk.pem"), str(keys_dir / "kiosk.pub")
    for pv, pb in ((bench_priv, bench_pub), (auditor_priv, auditor_pub),
                   (op_priv, op_pub)):
        keys.gen_keypair(pv, pb)
    print("  bench / auditor / kiosk-operator Ed25519 keys generated")

    # -------------------- P. proofing bench folds the real shop-A sheets
    section("P. Proofing bench: fold-read range -> signed binding record")
    manifests, _, images = extract_proof(
        SAMPLE / "sender/outbox/job-117-ed2.eml")
    _, manifest = manifests[0]
    approved = {normalized_hash(im): im
                for im in match_pages(manifest, images).values()}
    contract = json.loads((SAMPLE / "shopA/contracts/A.json").read_text())
    index_path = SAMPLE / "shopA/out/01-ed2-via-gatewayA/output_index.json"
    bench_dir = OUT / "bench"
    record, record_bytes, record_sig, report = \
        shelf_mod.build_binding_record(
            index_path, contract, manifest, approved,
            bench_priv, str(bench_dir))
    check("binding record covers the full physical range 1..18",
          record["range"] == {"first": 1, "last": 18, "positions": 18})
    check("fold evidence is signed into the record",
          record["fold_evidence"]["order_matches_manifest"]
          and len(record["fold_evidence"]["reading_order_sha256"]) == 64)
    check("every entry keeps its sheet source and leaf adjacency",
          all(e["source"]["sheet"] and e["faces"][0]["leaf"] >= 1
              for e in record["entries"]))
    check("record verifies under the bench public key",
          shelf_mod.verify_binding_record(record, record_sig, bench_pub))
    # adjacency never escapes the range
    check("no face adjacency escapes the signed range",
          all(e["faces"][0]["turn_to_position"] is None
              or 1 <= e["faces"][0]["turn_to_position"] <= 18
              for e in record["entries"]))

    # ----------------------- K. kiosk shelves and serves per authorization
    section("K. Remote kiosk shelves the verified binding and serves faces")
    station = kiosk_mod.Kiosk(str(OUT / "kiosk"), bench_pub, auditor_pub,
                              op_priv, op_pub)
    rid = station.shelf(record, record_sig, approved)
    check("kiosk shelves only a record that verifies", rid == record["record_id"])

    # two teachers: both licensed for the public lesson; teacher A also
    # holds a temporary extension withdrawable at noon
    lic_a, sig_a = licensing.issue_licence(
        auditor_priv, "teacher-a", CLASS_USE, PUBLIC_FACES, "v2",
        MORNING, WINDOW_END,
        extension={"positions": EXTENDED_FACES, "withdraw_at": NOON})
    lic_b, sig_b = licensing.issue_licence(
        auditor_priv, "teacher-b", CLASS_USE, PUBLIC_FACES, "v1",
        MORNING, WINDOW_END)
    check("both teacher licences verify under the auditor key",
          licensing.verify_licence(lic_a, sig_a, auditor_pub)
          and licensing.verify_licence(lic_b, sig_b, auditor_pub))

    face = station.read_face(rid, lic_a, sig_a, 5, now=MORNING,
                             classroom_use=CLASS_USE, terminal_format="v2")
    check("public face 5 is readable in class", face["allowed"]
          and face["sha256"] == manifest["page_order"][4])
    ext = station.read_face(rid, lic_a, sig_a, 14, now=MORNING,
                            classroom_use=CLASS_USE, terminal_format="v2")
    check("extended face 14 readable before noon with the temp grant",
          ext["allowed"])
    ext_b = station.read_face(rid, lic_b, sig_b, 14, now=MORNING,
                              classroom_use=CLASS_USE, terminal_format="v1")
    check("same face 14 denied to the public-only teacher (same shelf)",
          not ext_b["allowed"] and "grant" in ext_b["reason"])

    # unauthorized adjacent face must not appear via layers or leaf turns
    opening = station.render_opening(rid, lic_b, sig_b, 11, 12, now=MORNING,
                                     classroom_use=CLASS_USE,
                                     terminal_format="v1")
    check("opening renders only permitted slots (no hidden neighbour layer)",
          all(layer["allowed"] for layer in opening)
          and all(layer["image"] is not None for layer in opening))
    # the next face after the permitted opening (position 13, the inserted
    # leaf) is adjacent under the same physical appearance but unapproved
    # for teacher B: asking the kiosk for it returns a denial, no pixels
    next_face = station.read_face(rid, lic_b, sig_b, 13, now=MORNING,
                                  classroom_use=CLASS_USE,
                                  terminal_format="v1")
    check("the adjacent extended face 13 is a denial, not an image",
          not next_face["allowed"] and next_face["image"] is None)
    # and no permitted face carries a turn pointer the kiosk would resolve
    # into unauthorized content: every leaf mate is itself granted
    granted = licensing.permitted_positions(lic_b, MORNING)
    no_leak = all(
        (e["faces"][0]["turn_to_position"] is None
         or e["faces"][0]["turn_to_position"] in granted)
        for e in record["entries"] if e["position"] in granted)
    check("no granted face's leaf turn reaches an unapproved position",
          no_leak)
    # wrong classroom use and wrong format are independently refused
    other_use = station.read_face(rid, lic_a, sig_a, 5, now=MORNING,
                                  classroom_use="other-class",
                                  terminal_format="v2")
    check("a different classroom use is not covered", not other_use["allowed"])
    legacy_read = station.read_face(rid, lic_b, sig_b, 5, now=MORNING,
                                    classroom_use=CLASS_USE,
                                    terminal_format="v1")
    check("legacy v1 terminal reads its v1-licensed public face",
          legacy_read["allowed"])
    # terminals are backward but not forward compatible: a face-aware v2
    # licence packet must never render on yesterday's v1-only kiosk
    v2_on_v1 = station.read_face(rid, lic_a, sig_a, 5, now=MORNING,
                                 classroom_use=CLASS_USE,
                                 terminal_format="v1")
    check("v1-only kiosk cannot render a v2 (face-aware) licence packet",
          not v2_on_v1["allowed"] and "format" in v2_on_v1["reason"])
    v1_on_v2 = station.read_face(rid, lic_b, sig_b, 5, now=MORNING,
                                 classroom_use=CLASS_USE,
                                 terminal_format="v2")
    check("v2 terminal is backward compatible with the v1 packet",
          v1_on_v2["allowed"])

    # ---------------- T. tamper fold evidence only; then swap the licence
    section("T. Single-change experiments: fold evidence, then licence")
    tampered = deepcopy(record)
    tampered["fold_evidence"]["reading_order_sha256"] = "0" * 64
    try:
        station.shelf(tampered, record_sig, approved)
        tamper_ok = False
    except (kiosk_mod.KioskError, ValueError):
        tamper_ok = True
    check("changing only the fold evidence invalidates the record",
          tamper_ok)

    # same shelf, same appearance: replace only the teacher's licence with
    # a narrower one -> a previously readable face becomes unreadable
    lic_a_narrow, sig_a_narrow = licensing.issue_licence(
        auditor_priv, "teacher-a", CLASS_USE, PUBLIC_FACES[:6], "v2",
        MORNING, WINDOW_END, licence_id="licence-teacher-a-narrow")
    before = station.read_face(rid, lic_a, sig_a, 10, now=MORNING,
                               classroom_use=CLASS_USE,
                               terminal_format="v2")
    after = station.read_face(rid, lic_a_narrow, sig_a_narrow, 10,
                              now=MORNING, classroom_use=CLASS_USE,
                              terminal_format="v2")
    check("re-issuing only the teacher licence changes the readable result",
          before["allowed"] and not after["allowed"])
    # the untouched shelf still serves everyone else exactly as before
    unchanged = station.read_face(rid, lic_b, sig_b, 10, now=MORNING,
                                  classroom_use=CLASS_USE,
                                  terminal_format="v1")
    check("licence swap for one teacher does not move another's boundary",
          unchanged["allowed"])

    # ------------------ C. offline classroom through the library relay
    section("C. Offline afternoon class via library-school relay")
    link = relay_mod.Relay(station, auditor_pub)

    # before noon: teacher A opens the public lesson and also fetches an
    # extended face in flight (face 13)
    link.set_clock(MORNING)
    morning_public = link.fetch(rid, lic_a, sig_a, 3,
                                classroom_use=CLASS_USE,
                                terminal_format="v2")
    inflight = link.fetch(rid, lic_a, sig_a, 13, classroom_use=CLASS_USE,
                          terminal_format="v2")
    check("morning public face 3 and in-flight extended face 13 fetched",
          morning_public["allowed"] and inflight["allowed"])
    # noon withdrawal: the extension is pulled, public grant untouched
    link.set_clock(NOON)
    withdrawn_ext = link.fetch(rid, lic_a, sig_a, 14,
                               classroom_use=CLASS_USE,
                               terminal_format="v2")
    check("after noon the same teacher cannot fetch extended face 14",
          not withdrawn_ext["allowed"] and "grant" in withdrawn_ext["reason"])
    public_still = link.fetch(rid, lic_a, sig_a, 7, classroom_use=CLASS_USE,
                              terminal_format="v2")
    check("public lesson faces keep flowing after withdrawal",
          public_still["allowed"])
    # the leaf adjacent to a permitted public face under the same opening
    adjacent_after = link.fetch(rid, lic_a, sig_a, 13,
                                classroom_use=CLASS_USE,
                                terminal_format="v2")
    check("re-fetching the extended neighbour after noon is now denied",
          not adjacent_after["allowed"])
    # the earlier in-flight promise is still honourable from its lease
    lease = link.lease_for(13, "teacher-a")
    check("the pre-noon lease remains valid evidence of the in-flight grant",
          lease is not None and lease["extension_live_at_grant"])

    # actual page turn through the relay in the afternoon: public faces
    link.set_clock(AFTERNOON)
    first = link.fetch(rid, lic_a, sig_a, 11, classroom_use=CLASS_USE,
                       terminal_format="v2")
    turned = station.turn_leaf(rid, lic_a, sig_a, 11, now=AFTERNOON,
                               classroom_use=CLASS_USE,
                               terminal_format="v2")
    check("afternoon class really turns one leaf (11 -> 12)",
          first["allowed"] and turned["allowed"]
          and turned["position"] == 12)

    # full-day lease accounting around the noon withdrawal
    before, after_noon = link.leases_before_and_after_withdrawal(lic_a)
    ext_before = [l["position"] for l in before
                  if l["position"] in EXTENDED_FACES]
    ext_after = [l["position"] for l in after_noon
                 if l["position"] in EXTENDED_FACES]
    check("withdrawal boundary: extended leases stop exactly at noon",
          ext_before == [13] and ext_after == [])
    check("public leases exist both before and after noon (class continues)",
          any(l["position"] in PUBLIC_FACES for l in before)
          and any(l["position"] in PUBLIC_FACES for l in after_noon))

    # ----- legacy kiosk: yesterday's v1 format proves no extra face given
    section("C2. Legacy v1-only kiosk: export proves the permission edge")
    legacy_dir = OUT / "legacy_kiosk"
    packet_b = station.export_packet(
        rid, lic_b, sig_b, now=AFTERNOON, classroom_use=CLASS_USE,
        terminal_format="v1", out_dir=str(legacy_dir))
    check("v1 export contains exactly the 12 public faces",
          packet_b["face_count"] == 12
          and sorted(f["position"] for f in packet_b["faces"])
          == PUBLIC_FACES)
    check("v1 packet is the legacy flat format (no adjacency table)",
          "adjacency" not in packet_b
          and packet_b["profile"] == "kiosk-packet/v1")
    check("exported PDF and face files exist",
          (legacy_dir / "lesson.pdf").exists()
          and len(list(legacy_dir.glob("face-*.png"))) == 12)
    check("export re-verifies and carries no undeclared face",
          station.verify_export(str(legacy_dir), op_pub))

    # teacher A after noon: extension gone, so even the v2 export must now
    # carry only public faces -- withdrawal is visible in actual output
    v2_dir = OUT / "v2_afternoon"
    packet_a = station.export_packet(
        rid, lic_a, sig_a, now=AFTERNOON_LATE, classroom_use=CLASS_USE,
        terminal_format="v2", out_dir=str(v2_dir))
    check("after-noon v2 export dropped every extended face",
          sorted(f["position"] for f in packet_a["faces"])
          == PUBLIC_FACES)
    check("v2 packet keeps the signed adjacency table for public faces",
          packet_a.get("adjacency", {}).get(11) == 12
          and 13 not in packet_a.get("adjacency", {}))
    check("v2 export re-verifies with no undeclared face either",
          station.verify_export(str(v2_dir), op_pub))

    # local-copy route: pack the lesson before going offline, then read
    # only from the local packet, proving the copy cannot exceed the grant
    local_dir = OUT / "classroom_local_copy"
    station.export_packet(rid, lic_b, sig_b, now=MORNING,
                          classroom_use=CLASS_USE,
                          terminal_format="v1", out_dir=str(local_dir))
    local_positions = sorted(
        int(n[5:7]) for n in os.listdir(local_dir)
        if n.startswith("face-"))
    check("the offline local copy physically contains no extended face",
          local_positions == PUBLIC_FACES)

    station.export_audit_log(str(OUT / "kiosk_audit.jsonl"))
    section("SUMMARY")
    for name, ok in CHECKS:
        print("  [%s] %s" % ("OK" if ok else "FAIL", name))
    print("\nall %d kiosk checks passed" % len(CHECKS))
    print("artifacts under:", OUT.relative_to(ROOT))


if __name__ == "__main__":
    main()
