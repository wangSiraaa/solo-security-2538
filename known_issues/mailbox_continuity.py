"""An ordinary ready print job survives the refusal of a neighbouring job."""
import json
import sys
from pathlib import Path
from shutil import copy2, copytree
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from proofpress.prooflib.keys import gen_keypair
from proofpress.prooflib.receive import process_mailbox

ROOT = Path(__file__).resolve().parents[1]


def check_continuity():
    sample = ROOT / "proofpress/demo/out"
    names = ("01-ed2-via-gatewayA.eml", "03-ordinary.eml")
    with TemporaryDirectory(prefix="press-intake-") as location:
        root = Path(location)
        desk = root / "shopA"
        mailbox = root / "mailbox"
        mailbox.mkdir()
        copytree(sample / "shopA/keys", desk / "keys")
        copytree(sample / "shopA/contracts", desk / "contracts")
        copy2(sample / "shopA/jobs.json", desk / "jobs.json")
        for name in names:
            copy2(sample / "mailbox/shopA" / name, mailbox / name)
        gen_keypair(str(desk / "keys/shop.pem"), str(desk / "keys/shop.pub"))

        ordinary_pdf = Path("03-ordinary/ordinary_print.pdf")
        before = root / "before"
        verdicts = process_mailbox(str(desk), str(mailbox), str(before))
        assert [item["verdict"] for item in verdicts] == ["accepted", "ordinary"]
        assert (before / ordinary_pdf).read_bytes().startswith(b"%PDF")
        print("Control: print-ready ordinary mail produces a real PDF.")
        jobs = json.loads((desk / "jobs.json").read_text())
        jobs["job-117"]["contract"] = "A-BADINSERT"
        (desk / "jobs.json").write_text(json.dumps(jobs))
        after = root / "after"
        # the infeasible neighbour is quarantined as a rejected mail; the
        # inbox must stay open and still process the ordinary job
        verdicts_after = process_mailbox(str(desk), str(mailbox), str(after))
        assert any(v["verdict"] == "rejected"
                   and "insert placement mismatch" in (v["reason"] or "")
                   for v in verdicts_after), "infeasible job not quarantined"
        assert (after / ordinary_pdf).is_file(), (
            "ORDINARY_MAIL_LOST: a refused neighbouring job must not close the inbox"
        )
        print("Control: refused neighbour is quarantined, ordinary mail "
              "still prints.")


if __name__ == "__main__":
    check_continuity()
