"""Final QC Pass as a StageMovement (2026-12-03, Pankaj).

Until 2026-12-03 a Final QC Pass was recorded as a move into Final QC Pass
Hold (then a second move Pass Hold -> Ready for Sale). Since then there is no
hold stage: a Pass is one move Final QC -> Ready for Sale noted "Final QC
Passed — ...". `fqc_pass_movement()` matches both, so every report that counts
"passed Final QC" counts old and new passes once each:

  * old: to_stage = final_qc_pass_hold (the Pass Hold -> Ready move that
    followed starts from Pass Hold, so it isn't matched again)
  * new: final_qc -> ready_to_sale with a "Final QC Passed" note (a bulk
    Customise move Final QC -> Ready carries another note and was never a
    Final QC Pass, so it stays out, as before)

Fails need no helper: WorkID Status / Repair Summary already count any move
out of Final QC that isn't to Pass Hold / Ready for Sale as a Fail, and the
direct move now carries the "Final QC Failed — ..." note the Fail Hold move
had (Bucket details read it)."""
from sqlalchemy import and_, or_

FQC_PASS_NOTE = "Final QC Passed"


def fqc_pass_movement():
    from models.device import StageMovement, DeviceStage
    return or_(
        StageMovement.to_stage == DeviceStage.final_qc_pass_hold,
        and_(StageMovement.from_stage == DeviceStage.final_qc,
             StageMovement.to_stage == DeviceStage.ready_to_sale,
             StageMovement.notes.like(FQC_PASS_NOTE + "%")),
    )


def is_fqc_pass(from_stage, to_stage, notes) -> bool:
    """Python twin of fqc_pass_movement() for rows already loaded."""
    v = lambda x: getattr(x, "value", x) or ""
    if v(to_stage) == "final_qc_pass_hold":
        return True
    return (v(from_stage) == "final_qc" and v(to_stage) == "ready_to_sale"
            and (notes or "").startswith(FQC_PASS_NOTE))
