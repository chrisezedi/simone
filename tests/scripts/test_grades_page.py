"""The grades page's agreement counting between the owner's grades and an eval's."""

from scripts.grades.page import Agreement


def test_agreement_counts_only_where_both_said_pass_or_fail() -> None:
    a = Agreement()
    for human, judged in [
        ("pass", "pass"),
        ("fail", "fail"),
        ("fail", "pass"),  # false pass
        ("pass", "fail"),  # false fail
        ("pass", "unsure"),
        ("unsure", "pass"),
    ]:
        a.add(human, judged)
    assert (a.graded, a.compared, a.agreed) == (6, 4, 2)
    assert (a.false_pass, a.false_fail) == (1, 1)
    assert (a.eval_unsure, a.human_unsure) == (1, 1)
